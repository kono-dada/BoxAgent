"""Metal prefill kernels for the local Qwen worker on M3 Pro."""

import ctypes
import sys
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from importlib import import_module
from time import monotonic
from typing import TYPE_CHECKING, Any, cast

# The cut falls inside the 960 image tokens of a full six-frame review.
_IMAGE_PREFIX_TOKENS = 896


@dataclass
class _PrefixCapture:
    convolutions: list[Any] = field(default_factory=list)
    recurrences: list[Any] = field(default_factory=list)
    complete: bool = True


@dataclass(frozen=True)
class _SavedPrefix:
    tokens: bytes
    positions: bytes
    layers: tuple[tuple[Any, ...], ...]


_capture: ContextVar[_PrefixCapture | None] = ContextVar("visual_prefix_capture", default=None)
_suffix: ContextVar[bool] = ContextVar("visual_prefix_suffix", default=False)


class _PrefixUnavailable(RuntimeError):
    """The current suffix cannot use the same projection as a complete prompt."""


class ImagePrefixCache:
    """Keep the image portion of one verified Qwen prefill for another question."""

    def __init__(self) -> None:
        self.saved: _SavedPrefix | None = None
        self.previous_features: Any = None
        self.revisited = False

    def prefill(
        self, embedded: Any, ids: Any, cache: list[Any], chunk: int, language: Any,
        run: Callable[[int], None],
    ) -> None:
        mx = import_module("mlx.core")
        np = import_module("numpy")

        features = getattr(embedded, "prefix_image", None)
        length = ids.shape[1] - 1
        # Live capture usually supplies a new image every time. Begin saving only after
        # the caller has actually asked another question about the same visual features.
        if features is None or features is not self.previous_features:
            self.saved = None
            capture_next = self.revisited
            self.previous_features = features
            self.revisited = False
            if features is None or not capture_next:
                run(0)
                return
        else:
            self.revisited = True
        if not _normal_memory_pressure():
            self.saved = None
            run(0)
            return
        # Below 1025 input rows the pinned MLX switches its reduction for small
        # quantized projections. Reuse only the full-prompt dispatch checked here.
        if (
            getattr(embedded, "image_end", 0) < _IMAGE_PREFIX_TOKENS
            or not 1024 < length <= min(chunk, 1536) or len(cache) != 24
        ):
            run(0)
            return
        position_ids = embedded.position_ids
        if (
            ids.dtype not in (mx.int32, mx.int64) or position_ids.dtype not in (mx.int32, mx.int64)
            or position_ids.shape != (3, 1, ids.shape[1])
        ):
            run(0)
            return
        # Both index arrays were read on the CPU while constructing these embeddings.
        # A GPU slice followed by item()/tolist() drains unrelated queued vision work.
        tokens = np.asarray(ids)[0, :_IMAGE_PREFIX_TOKENS].tobytes()
        positions = np.asarray(position_ids)[..., :_IMAGE_PREFIX_TOKENS].tobytes()
        saved = self.saved
        if saved is not None and saved.tokens == tokens and saved.positions == positions:
            for entry, state in zip(cache, saved.layers, strict=True):
                entry.state = list(state)
            suffix_scope = _suffix.set(True)
            try:
                run(_IMAGE_PREFIX_TOKENS)
                return
            except (RuntimeError, MemoryError):
                cache[:] = language.make_cache()
                self.saved = None
            finally:
                _suffix.reset(suffix_scope)
            run(0)
            return

        self.saved = None
        captured = _PrefixCapture()
        scope = _capture.set(captured)
        try:
            run(0)
        finally:
            _capture.reset(scope)
        if (
            not captured.complete or len(captured.convolutions) != 18
            or len(captured.recurrences) != 18
        ):
            return
        recurrent = iter(zip(captured.convolutions, captured.recurrences, strict=True))
        layers = tuple(
            tuple(value[:, :, :_IMAGE_PREFIX_TOKENS, :] for value in entry.state) if i % 4 == 3
            else next(recurrent)
            for i, entry in enumerate(cache)
        )
        # MLX evaluates the extra state only when a later question actually consumes it.
        self.saved = _SavedPrefix(tokens, positions, layers)


def _normal_memory_pressure() -> bool:
    """Darwin reports 1 at normal pressure, 2 at warning and 4 at critical."""
    try:
        query = ctypes.CDLL(None).sysctlbyname
        query.argtypes = (ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
                          ctypes.c_void_p, ctypes.c_size_t)
        query.restype = ctypes.c_int
        level = ctypes.c_int()
        size = ctypes.c_size_t(ctypes.sizeof(level))
        return (
            query(b"kern.memorystatus_vm_pressure_level", ctypes.byref(level),
                  ctypes.byref(size), None, 0) == 0 and level.value == 1
        )
    except (AttributeError, OSError):
        return False


def enable_language_prefill(model: Any) -> None:
    """Reuse expanded Qwen projection weights for large prompts on the M3 Pro."""
    mx = import_module("mlx.core")
    nn = import_module("mlx.nn")
    swiglu = import_module("mlx_vlm.models.activations").swiglu
    if TYPE_CHECKING:
        from .mlx_types import Module, QuantizedLinear
        from .mlx_types import QwenMLP as Qwen3_5MLP
    else:
        Module = nn.Module
        QuantizedLinear = nn.QuantizedLinear
        Qwen3_5MLP = import_module("mlx_vlm.models.qwen3_5.language").Qwen3_5MLP

    if (
        getattr(model.config, "model_type", None) != "qwen3_5"
        or mx.default_device() != mx.gpu
        or mx.device_info().get("architecture") != "applegpu_g15s"
    ):
        return

    expanded: dict[int, tuple[Any, Any, Any, Any]] = {}
    next_pressure_check = 0.0
    retain = False

    def cached_weight(weight: Any, scales: Any, biases: Any) -> Any | None:
        nonlocal next_pressure_check, retain
        now = monotonic()
        if now >= next_pressure_check:
            next_pressure_check = now + 1.0
            retain = _normal_memory_pressure()
            if not retain and expanded:
                expanded.clear()
                mx.clear_cache()
        if not retain:
            return None
        key = id(weight)
        entry = expanded.get(key)
        if entry is None or entry[1] is not scales or entry[2] is not biases:
            dense = mx.dequantize(weight, scales, biases, group_size=64, bits=4)
            entry = (weight, scales, biases, dense)
            expanded[key] = entry
        return entry[3]

    class DensePrefill(QuantizedLinear):
        def __init__(self, original: QuantizedLinear, *, keep_shape: bool = False) -> None:
            nn.Module.__init__(self)
            self.group_size, self.bits = original.group_size, original.bits
            self.mode = original.mode
            self.keep_shape = keep_shape
            for key in ("weight", "scales", "biases"):
                self[key] = original[key]
            self.freeze()
            self.train(original.training)

        def __call__(self, x: Any) -> Any:
            suffix = _suffix.get()
            if self.keep_shape:
                if suffix:
                    padded = mx.pad(x, ((0, 0), (_IMAGE_PREFIX_TOKENS, 0), (0, 0)))
                    return super().__call__(padded)[:, _IMAGE_PREFIX_TOKENS:]
                return super().__call__(x)
            # MLX takes a different reduction path for shorter quantized projections.
            if (
                x.ndim == 3 and x.shape[0] == 1 and (512 < x.shape[1] <= 2048 or suffix)
                and x.dtype == mx.bfloat16 and mx.default_device() == mx.gpu
            ):
                dense = cached_weight(self.weight, self.scales, self.biases)
                if dense is not None:
                    if suffix and self.weight.shape in ((1024, 256), (1024, 448)):
                        # A real output-channel batch keeps MLX on its full-prompt GEMM.
                        # Splitting the reduction dimension can change BF16 rounding.
                        rows, channels = dense.shape
                        groups = dense.reshape(2, rows // 2, channels).transpose(0, 2, 1)
                        return (x @ groups).transpose(1, 0, 2).reshape(1, x.shape[1], rows)
                    result = x @ dense.T
                    capture = _capture.get()
                    if capture is not None and self.weight.shape == (6144, 128):
                        conv_rows = mx.arange(_IMAGE_PREFIX_TOKENS - 3, _IMAGE_PREFIX_TOKENS)
                        capture.convolutions.append(mx.take(result, conv_rows, axis=1))
                    return result
                if suffix:
                    raise _PrefixUnavailable
                if (capture := _capture.get()) is not None:
                    capture.complete = False
            return super().__call__(x)

    def retain_projection(
        owner: Module, name: str, shape: tuple[int, int], *, keep_shape: bool = False,
    ) -> None:
        part = getattr(owner, name, None)
        if (
            part is not None and type(part) is QuantizedLinear
            and "bias" not in part and part.biases is not None
            and (part.bits, part.group_size, part.mode) == (4, 64, "affine")
            and part.weight.dtype == mx.uint32 and part.weight.shape == shape
            and part.scales.shape == part.biases.shape == (shape[0], shape[1] // 8)
            and part.scales.dtype == part.biases.dtype == mx.bfloat16
        ):
            setattr(owner, name, DensePrefill(part, keep_shape=keep_shape))

    class PackedMLP(Qwen3_5MLP):
        def __init__(self, original: Qwen3_5MLP) -> None:
            nn.Module.__init__(self)
            self.gate_proj = original.gate_proj
            self.up_proj = original.up_proj
            self.down_proj = original.down_proj
            gate, up = self.gate_proj, self.up_proj
            weights, scales, biases = (
                mx.concatenate([gate[key], up[key]], axis=0)
                for key in ("weight", "scales", "biases")
            )
            mx.eval(weights, scales, biases)
            for key, joined in (("weight", weights), ("scales", scales), ("biases", biases)):
                # The verifier still sees its original projections as views of the same storage.
                gate[key], up[key] = mx.split(joined, 2, axis=0)

            def project(x: Any) -> Any:
                if (x.shape[1] >= 512 or _suffix.get()) and x.dtype == mx.bfloat16:
                    # MLX's dense prefill GEMM takes these same unpacked affine weights.
                    # Decode still reads the original four-bit weights.
                    dense = (cached_weight(weights, scales, biases)
                             if mx.default_device() == mx.gpu else None)
                    if dense is None:
                        if _suffix.get():
                            raise _PrefixUnavailable
                        dense = mx.dequantize(weights, scales, biases, group_size=64, bits=4)
                    return x @ dense.T
                return mx.quantized_matmul(
                    x, weights, scales, biases, transpose=True, group_size=64, bits=4,
                    mode="affine",
                )

            self.project = project
            self.train(original.training)

        def __call__(self, x: Any) -> Any:
            if x.ndim != 3 or x.shape[0] != 1 or (x.shape[1] < 128 and not _suffix.get()):
                return super().__call__(x)
            gate, up = mx.split(self.project(x), 2, axis=-1)
            return self.down_proj(swiglu(gate, up))

    for layer in model.language_model.model.layers:
        if getattr(layer, "is_linear", None) is True:
            for name in ("in_proj_a", "in_proj_b"):
                retain_projection(layer.linear_attn, name, (16, 128), keep_shape=True)
            retain_projection(layer.linear_attn, "in_proj_qkv", (6144, 128))
            retain_projection(layer.linear_attn, "in_proj_z", (2048, 128))
            retain_projection(layer.linear_attn, "out_proj", (1024, 256))
        elif getattr(layer, "is_linear", None) is False:
            for name in ("k_proj", "v_proj"):
                retain_projection(layer.self_attn, name, (512, 128), keep_shape=True)
            retain_projection(layer.self_attn, "q_proj", (4096, 128))
            retain_projection(layer.self_attn, "o_proj", (1024, 256))
        retain_projection(layer.mlp, "down_proj", (1024, 448))
        mlp = layer.mlp
        if type(mlp) is not Qwen3_5MLP:
            continue
        gate, up = mlp.gate_proj, mlp.up_proj
        if all(
            type(p) is nn.QuantizedLinear and "bias" not in p and p.biases is not None
            and (p.bits, p.group_size, p.mode) == (4, 64, "affine")
            for p in (gate, up)
        ) and (
            gate.weight.shape == up.weight.shape == (3584, 128)
            and gate.scales.dtype == up.scales.dtype == mx.bfloat16
            and gate.biases.dtype == up.biases.dtype == mx.bfloat16
        ):
            try:
                layer.mlp = PackedMLP(mlp)
            except (MemoryError, RuntimeError, ValueError) as exc:
                print(f"Could not pack further Qwen prefill projections: {exc}", file=sys.stderr)
                return


def _make_kernel(mx: Any, *, masked: bool) -> Any:
    mask_input = ["mask"] if masked else []
    active = "mask[token]" if masked else "true"
    return mx.fast.metal_kernel(
        name="boxagent_wuwa_gated_delta" + ("_masked" if masked else ""),
        input_names=["q", "k", "v", "g", "beta", "state_in", "length", *mask_input],
        output_names=["y", "state_out"],
        source="""
            const uint head = thread_position_in_grid.z;
            const uint row_start = thread_position_in_grid.y * 4;
            const uint lane = thread_index_in_simdgroup;
            const uint key_start = lane * 4;
            const uint state_offset = (head * 128 + row_start) * 128 + key_start;
            float state[4][4];
            for (uint row = 0; row < 4; ++row)
                for (uint key = 0; key < 4; ++key)
                    state[row][key] = state_in[state_offset + row * 128 + key];

            for (uint token = 0; token < length[0]; ++token) {
                const uint gate = token * 16 + head;
                const uint values = gate * 128 + row_start;
                float output[4] = {0.0f};
                if (ACTIVE_TOKEN) {
                    const uint offset = gate * 128 + key_start;
                    float keys[4], queries[4];
                    for (uint key = 0; key < 4; ++key) {
                        keys[key] = float(k[offset + key]);
                        queries[key] = float(q[offset + key]);
                    }
                    const float decay = g[gate];
                    const float mix = beta[gate];
                    for (uint row = 0; row < 4; ++row) {
                        float memory = 0.0f;
                        for (uint key = 0; key < 4; ++key) {
                            state[row][key] *= decay;
                            memory += state[row][key] * keys[key];
                        }
                        const float delta = (float(v[values + row]) - simd_sum(memory)) * mix;
                        for (uint key = 0; key < 4; ++key) {
                            state[row][key] = state[row][key] + keys[key] * delta;
                            output[row] += state[row][key] * queries[key];
                        }
                    }
                    for (uint row = 0; row < 4; ++row)
                        output[row] = simd_sum(output[row]);
                }
                if (lane == 0)
                    for (uint row = 0; row < 4; ++row)
                        y[values + row] = bfloat16_t(output[row]);
            }
            for (uint row = 0; row < 4; ++row)
                for (uint key = 0; key < 4; ++key)
                    state_out[state_offset + row * 128 + key] = state[row][key];
        """.replace("ACTIVE_TOKEN", active),
    )


def _prefix_recurrence(
    backend: Any, k: Any, v: Any, g: Any, beta: Any, state: Any, mask: Any,
) -> Any:
    """Describe the stock FP32 state update without scheduling it on the live stream."""
    mx = import_module("mlx.core")

    name = "_gated_delta_state_kernel" + ("_masked" if mask is not None else "")
    kernel = getattr(backend, name, None)
    if kernel is None:
        return None
    inputs = [k, v, g, beta, state, mx.array([_IMAGE_PREFIX_TOKENS], dtype=mx.int32), k.shape[1]]
    if mask is not None:
        inputs.append(mask)
    return kernel(
        inputs=inputs, template=[("StT", state.dtype), ("Dk", 128), ("Dv", 128),
                                 ("Hk", 16), ("Hv", 16)],
        grid=(32, 128, 16), threadgroup=(32, 4, 1),
        output_shapes=[state.shape], output_dtypes=[state.dtype],
    )[0]


def enable_delta_prefill(model: Any) -> None:
    mx = import_module("mlx.core")

    if (
        getattr(model.config, "model_type", None) != "qwen3_5"
        or mx.default_device() != mx.gpu
        or mx.device_info().get("architecture") != "applegpu_g15s"
    ):
        return

    backend: Any = import_module("mlx_vlm.models.qwen3_5.gated_delta")
    original = backend.gated_delta_kernel
    report_first_use = False

    def prefill(
        q: Any,
        k: Any,
        v: Any,
        g: Any,
        beta: Any,
        state: Any,
        mask: Any = None,
    ) -> tuple[Any, Any]:
        nonlocal report_first_use
        length = q.shape[1]
        if (
            (length < 128 and not _suffix.get())
            or q.shape != (1, length, 16, 128)
            or k.shape != q.shape
            or v.shape != q.shape
            or q.dtype != mx.bfloat16
            or k.dtype != q.dtype
            or v.dtype != q.dtype
            or g.shape != (1, length, 16)
            or beta.shape != g.shape
            or g.dtype != mx.float32
            or beta.dtype != mx.bfloat16
            or state.shape != (1, 16, 128, 128)
            or state.dtype != mx.float32
            or (mask is not None and (mask.shape != (1, length) or mask.dtype != mx.bool_))
        ):
            return cast(tuple[Any, Any], original(q, k, v, g, beta, state, mask))
        inputs = [q, k, v, g, beta, state, mx.array([length], dtype=mx.uint32)]
        if mask is not None:
            inputs.append(mask)
        y, after = kernels[mask is not None](
            inputs=inputs, grid=(32, 32, 16), threadgroup=(32, 4, 1),
            output_shapes=[v.shape, state.shape], output_dtypes=[v.dtype, state.dtype],
        )
        capture = _capture.get()
        if capture is not None and length >= _IMAGE_PREFIX_TOKENS:
            middle = _prefix_recurrence(backend, k, v, g, beta, state, mask)
            if middle is not None:
                capture.recurrences.append(middle)
        if report_first_use:
            print("Local vision uses the grouped Gated DeltaNet Metal kernel", file=sys.stderr)
            report_first_use = False
        return y, after

    try:
        kernels = {masked: _make_kernel(mx, masked=masked) for masked in (False, True)}
        # Force Metal compilation before serving requests and check both mask variants.
        values = mx.broadcast_to((mx.arange(128) / 2048).astype(mx.bfloat16), (1, 128, 16, 128))
        gate = mx.full((1, 128, 16), 0.875, dtype=mx.float32)
        mix = mx.full(gate.shape, 0.5, dtype=mx.bfloat16)
        state = mx.full((1, 16, 128, 128), 0.016, dtype=mx.float32)
        for mask in (None, mx.arange(128)[None, :] % 5 != 0):
            args = (values, values, values, gate, mix, state, mask)
            actual, expected = prefill(*args), original(*args)
            if not all(mx.array_equal(a, b).item() for a, b in zip(actual, expected, strict=True)):
                raise RuntimeError("Metal prefill differs from the stock recurrence")
    except (RuntimeError, ValueError) as exc:
        print(f"Metal prefill unavailable; using the stock kernel: {exc}", file=sys.stderr)
        return
    report_first_use = True
    backend.gated_delta_kernel = prefill
