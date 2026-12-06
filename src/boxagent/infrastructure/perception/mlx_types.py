"""Structural types for the optional MLX classes extended by the vision worker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    class Module(dict[str, Any]):
        training: bool
        def freeze(self) -> None:
            raise NotImplementedError
        def train(self, mode: bool = True) -> Module:
            raise NotImplementedError

    class QuantizedLinear(Module):
        weight: Any
        scales: Any
        biases: Any
        group_size: int
        bits: int
        mode: str
        def __call__(self, value: Any) -> Any:
            raise NotImplementedError

    class QwenMLP(Module):
        gate_proj: QuantizedLinear
        up_proj: QuantizedLinear
        down_proj: QuantizedLinear
        def __call__(self, value: Any) -> Any:
            raise NotImplementedError

    @dataclass
    class InputEmbeddingsFeatures:
        inputs_embeds: Any = None
        position_ids: Any = None
        rope_deltas: Any = None
