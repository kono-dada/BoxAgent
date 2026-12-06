"""Resident text-only MLX worker. Stdout is reserved for the JSONL protocol."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import time
from collections.abc import Mapping
from itertools import batched
from pathlib import Path
from typing import Protocol

# The installed vision Python owns MLX. The checkout supplies the shared prompts.


class Generator(Protocol):
    def __call__(self, instruction: str, material: str, *, max_tokens: int) -> str: ...


def extract_json_object(text: str) -> dict[str, object]:
    from boxagent.infrastructure.memory.jev_mem.extraction_payloads import json_object_from_text

    return json_object_from_text(text)


def rss_mb() -> float:
    import resource

    divisor = 1024 * 1024 if sys.platform == "darwin" else 1024
    # ru_maxrss is the resident-set high-water mark for the lifetime of this process.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / divisor


def load_generator(model_path: Path) -> Generator:
    import importlib

    loader = importlib.import_module("mlx_vlm.utils")
    templates = importlib.import_module("mlx_vlm.prompt_utils")
    generator = importlib.import_module("mlx_vlm.generate.dispatch")
    model, processor = loader.load(str(model_path))
    config = model.config
    kind = (
        config.get("model_type")
        if isinstance(config, dict)
        else getattr(config, "model_type", None)
    )
    if kind == "qwen3_5":
        try:
            prefill = importlib.import_module("wuwa_mlx_prefill")
            prefill.enable_delta_prefill(model)
            prefill.enable_language_prefill(model)
        except (ImportError, AttributeError, OSError, RuntimeError, ValueError) as error:
            print(f"Optional language prefill unavailable: {type(error).__name__}", file=sys.stderr)

    def generate(instruction: str, material: str, *, max_tokens: int) -> str:
        # Use a static system message and a separate user payload. Do not reuse image KV state.
        prompt = templates.apply_chat_template(
            processor,
            config,
            [
                {"role": "system", "content": instruction},
                {"role": "user", "content": material},
            ],
            num_images=0,
            enable_thinking=False,
        )
        result = generator.generate(
            model,
            processor,
            prompt,
            temperature=0.0,
            max_tokens=max_tokens,
            repetition_penalty=1.08,
            repetition_context_size=64,
        )
        return str(result.text)

    return generate


def _read_object(
    generate: Generator,
    instruction: str,
    material: str,
    *,
    max_tokens: int,
) -> dict[str, object]:
    raw = generate(instruction, material, max_tokens=max_tokens)
    try:
        return extract_json_object(raw)
    except ValueError:
        retry = generate(
            instruction + " Return exactly one complete valid JSON object without commentary.",
            material,
            max_tokens=max_tokens,
        )
        return extract_json_object(retry)


def _text(row: Mapping[str, object], key: str) -> str:
    value = row.get(key, "")
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    return value


def handle(request: dict[str, object], generate: Generator) -> dict[str, object]:
    from boxagent.infrastructure.memory.jev_mem.core.entity_extraction import extract_entities
    from boxagent.infrastructure.memory.jev_mem.extraction_payloads import (
        TURN_SYSTEM,
        grounded_terms,
        merge_windows,
        object_dict,
        restrict_window,
        session_material,
        session_system_for_turns,
    )

    started = time.monotonic()
    operation = request.get("operation")
    if operation in ("health", "shutdown"):
        return {"status": "ready" if operation == "health" else "stopped", "rss_mb": rss_mb()}
    if operation == "extract_turn":
        text, speaker = _text(request, "text"), _text(request, "speaker")
        raw = _read_object(
            generate,
            TURN_SYSTEM,
            json.dumps(
                {
                    "text": text,
                    "speaker": speaker,
                    "timestamp": _text(request, "timestamp"),
                },
                ensure_ascii=False,
            ),
            max_tokens=256,
        )
        if not isinstance(raw.get("entities"), list):
            raise ValueError("Missing turn entities")
        return {
            "entities": grounded_terms(raw.get("entities"), text, speaker),
            "topics": grounded_terms(raw.get("topics"), text, speaker),
            "elapsed_ms": (time.monotonic() - started) * 1000,
            "rss_mb": rss_mb(),
        }
    if operation == "consolidate_session":
        scope, session_id = _text(request, "scope"), _text(request, "session_id")
        supplied = request.get("turns")
        if not session_id or not isinstance(supplied, list):
            raise ValueError("A session_id and a list of turns are required")
        turns = [object_dict(row) for row in supplied]
        results, fallbacks = [], 0
        for window in batched(turns, 18):
            try:
                result = _read_object(
                    generate,
                    session_system_for_turns(window),
                    session_material(window, scope=scope, session_id=session_id),
                    max_tokens=2048,
                )
                if not any(key in result for key in ("turn_entities", "claims", "cards")):
                    raise ValueError("Missing session extraction fields")
            except ValueError:
                fallbacks += 1
                result = {
                    "turn_entities": {
                        _text(row, "source_id"): extract_entities(
                            _text(row, "text"),
                            speaker=_text(row, "speaker"),
                        )
                        for row in window
                    }
                }
            results.append(restrict_window(result, window))
        return {
            "plan": {"scope": scope, "session_id": session_id, **merge_windows(results)},
            "elapsed_ms": (time.monotonic() - started) * 1000,
            "windows": len(results),
            "rss_mb": rss_mb(),
            "fallback_used": bool(fallbacks),
            "fallback_windows": fallbacks,
        }
    raise ValueError("Unknown worker operation")


def emit(payload: dict[str, object]) -> None:
    print(json.dumps(payload, ensure_ascii=False, allow_nan=False), flush=True)


def main() -> None:
    # Direct CLI invocation with the vision interpreter still resolves checkout modules.
    source = str(Path(__file__).resolve().parents[1] / "src")
    if source not in sys.path:
        sys.path.insert(0, source)
    from boxagent.infrastructure.memory.jev_mem.extraction_payloads import MODEL_PATH, object_dict

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=MODEL_PATH)
    args = parser.parse_args()
    model = args.model.expanduser().resolve()
    if not model.is_dir():
        raise SystemExit(f"MLX model directory does not exist: {model}")
    with contextlib.redirect_stdout(sys.stderr):
        generate = load_generator(model)
    emit({"ready": True, "model": str(model), "rss_mb": rss_mb()})
    for line in sys.stdin:
        request: dict[str, object] = {}
        try:
            request = object_dict(json.loads(line))
            with contextlib.redirect_stdout(sys.stderr):
                result = handle(request, generate)
            emit({"id": request.get("id"), "ok": True, "result": result})
        except Exception as error:
            print(f"Memory extraction failed: {type(error).__name__}", file=sys.stderr)
            emit({"id": request.get("id"), "ok": False, "error": type(error).__name__})
        if request.get("operation") == "shutdown":
            break


if __name__ == "__main__":
    main()
