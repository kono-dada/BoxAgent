"""Local JSONL and metered DeepSeek implementations of session extraction."""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from itertools import batched
from pathlib import Path
from queue import Empty, Queue
from threading import RLock, Thread
from time import monotonic
from types import TracebackType
from typing import Protocol

from boxagent.core.paths import SOURCE_ROOT
from boxagent.domain.memory.policy import contains_secret

from .core.entity_extraction import extract_entities
from .core.session_consolidation import (
    ConsolidationPlan,
    SessionTurn,
    parse_consolidation_request,
    validate_consolidation_plan,
)
from .extraction_payloads import (
    MLX_PYTHON,
    MODEL_PATH,
    grounded_terms,
    merge_windows,
    object_dict,
    session_material,
    session_system_for_turns,
)
from .extraction_payloads import (
    json_object_from_text as json_object_from_text,
)


@dataclass
class DeepSeekUsage:
    prompt_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int = 0
    completion_tokens: int = 0

    @property
    def cost_cny(self) -> float:
        return (
            self.prompt_cache_miss_tokens * 2
            + self.prompt_cache_hit_tokens * 0.04
            + self.completion_tokens * 8
        ) / 1_000_000

    @property
    def off_peak_cost_cny(self) -> float:
        return self.cost_cny / 2

    def add(self, other: DeepSeekUsage) -> None:
        self.prompt_tokens += other.prompt_tokens
        self.prompt_cache_hit_tokens += other.prompt_cache_hit_tokens
        self.prompt_cache_miss_tokens += other.prompt_cache_miss_tokens
        self.completion_tokens += other.completion_tokens

    @classmethod
    def from_response(cls, usage: object) -> DeepSeekUsage:
        def field_value(key: str) -> object:
            return usage.get(key) if isinstance(usage, Mapping) else getattr(usage, key, None)

        def count(key: str) -> int:
            value = field_value(key)
            if type(value) is not int or value < 0:
                raise ValueError(f"Missing or invalid DeepSeek usage field: {key}")
            return value

        prompt = count("prompt_tokens")
        output = count("completion_tokens")
        hit_value = field_value("prompt_cache_hit_tokens")
        miss_value = field_value("prompt_cache_miss_tokens")
        details = field_value("prompt_tokens_details")
        if hit_value is None and miss_value is None:
            hit_value = (
                details.get("cached_tokens")
                if isinstance(details, Mapping)
                else getattr(details, "cached_tokens", None)
            )
        if type(hit_value) is int and miss_value is None:
            miss_value = prompt - hit_value
        if type(miss_value) is int and hit_value is None:
            hit_value = prompt - miss_value
        if (
            type(hit_value) is not int
            or type(miss_value) is not int
            or min(hit_value, miss_value) < 0
            or hit_value + miss_value != prompt
        ):
            raise ValueError("DeepSeek usage did not provide an exact prompt cache split")
        return cls(prompt, hit_value, miss_value, output)


@dataclass
class ExtractionTelemetry:
    calls: int = 0
    windows: int = 0
    elapsed_seconds: float = 0.0
    peak_rss_mb: float = 0.0
    fallback_count: int = 0
    restarts: int = 0
    usage: DeepSeekUsage = field(default_factory=DeepSeekUsage)

    @property
    def elapsed_ms_total(self) -> float:
        return self.elapsed_seconds * 1000

    def payload(self) -> dict[str, object]:
        return {
            **asdict(self),
            "cost_cny": self.usage.cost_cny,
            "off_peak_cost_cny": self.usage.off_peak_cost_cny,
        }


class CompletionEndpoint(Protocol):
    def create(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        response_format: dict[str, str],
        max_tokens: int,
        extra_body: dict[str, object] | None = None,
    ) -> object: ...


class ChatEndpoint(Protocol):
    @property
    def completions(self) -> CompletionEndpoint: ...


class ChatClient(Protocol):
    @property
    def chat(self) -> ChatEndpoint: ...


def _plan(
    payload: Mapping[str, object],
    turns: Sequence[SessionTurn],
    scope: str,
    session_id: str,
) -> ConsolidationPlan:
    plan, _ = parse_consolidation_request(
        {"scope": scope, "session_id": session_id, **merge_windows([payload])},
        [asdict(turn) for turn in turns],
    )
    return validate_consolidation_plan(plan, turns)


def _ground_plan(
    plan: ConsolidationPlan,
    turns: Sequence[SessionTurn],
    *,
    fallback: bool,
) -> tuple[ConsolidationPlan, bool]:
    merged: dict[str, list[str]] = {}
    used = False
    for turn in turns:
        terms = grounded_terms(plan.turn_entities.get(turn.source_id), turn.text, turn.speaker)
        if not terms and fallback:
            terms = extract_entities(turn.text, speaker=turn.speaker)
            used |= bool(terms)
        if terms or turn.source_id in plan.turn_entities:
            merged[turn.source_id] = terms
    return ConsolidationPlan(plan.scope, plan.session_id, merged, plan.claims, plan.cards), used


class _WorkerLost(RuntimeError):
    pass


class LocalMlxMemoryExtractor:
    def __init__(
        self,
        *,
        python: Path | str | None = None,
        model: Path | str | None = None,
        worker_script: Path | str | None = None,
        startup_timeout: float = 45,
        request_timeout: float = 120,
    ) -> None:
        fallback_python = Path.cwd() / ".runtime/vision-venv/bin/python"
        default_python = (
            fallback_python
            if not MLX_PYTHON.is_file() and fallback_python.is_file()
            else MLX_PYTHON
        )
        self.python = Path(python or default_python).expanduser()
        self.model = Path(model or MODEL_PATH).expanduser()
        self.worker_script = Path(worker_script) if worker_script is not None else None
        self.startup_timeout = startup_timeout
        self.request_timeout = request_timeout
        self.telemetry = ExtractionTelemetry()
        self._lock = RLock()
        self._process: subprocess.Popen[str] | None = None
        self._sequence = 0

    @property
    def fallback_count(self) -> int:
        return self.telemetry.fallback_count

    @property
    def elapsed_ms_total(self) -> float:
        return self.telemetry.elapsed_ms_total

    def _exchange(
        self,
        process: subprocess.Popen[str],
        request: dict[str, object] | None,
        timeout: float,
    ) -> dict[str, object]:
        stdout, stdin = process.stdout, process.stdin
        if stdout is None or stdin is None:
            raise _WorkerLost("MLX stdio pipe unavailable")
        reply: Queue[str | Exception] = Queue(maxsize=1)

        def run() -> None:
            try:
                if request is not None:
                    stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
                    stdin.flush()
                reply.put(stdout.readline())
            except (OSError, ValueError) as error:
                reply.put(error)

        Thread(target=run, daemon=True, name="memory-mlx-stdio").start()
        try:
            line = reply.get(timeout=timeout)
        except Empty as error:
            raise _WorkerLost("MLX worker timed out") from error
        if isinstance(line, Exception) or not line:
            raise _WorkerLost("MLX worker pipe closed")
        try:
            return object_dict(json.loads(line))
        except ValueError as error:
            raise _WorkerLost("Malformed MLX worker response") from error

    def _rss(self, row: dict[str, object]) -> None:
        rss = row.get("rss_mb")
        if isinstance(rss, (float, int)) and not isinstance(rss, bool):
            self.telemetry.peak_rss_mb = max(float(rss), self.telemetry.peak_rss_mb)

    def _start(self) -> subprocess.Popen[str]:
        if self._process is not None and self._process.poll() is None:
            return self._process
        self._stop()
        inherited = (
            "HOME",
            "PATH",
            "TMPDIR",
            "TEMP",
            "TMP",
            "LANG",
            "LC_ALL",
            "SYSTEMROOT",
            "WINDIR",
            "HF_HOME",
            "HF_HUB_CACHE",
            "TRANSFORMERS_CACHE",
            "XDG_CACHE_HOME",
            "OMP_NUM_THREADS",
        )
        env = {
            **{name: os.environ[name] for name in inherited if name in os.environ},
            "PYTHONPATH": str(SOURCE_ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
        }
        worker = ([str(self.worker_script)] if self.worker_script is not None else
                  ["-m", "boxagent.infrastructure.memory.memory_write_worker"])
        self._process = subprocess.Popen(
            [str(self.python), "-u", *worker, "--model", str(self.model)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        ready = self._exchange(self._process, None, self.startup_timeout)
        if ready.get("ready") is not True:
            raise _WorkerLost("Invalid MLX worker handshake")
        self._rss(ready)
        return self._process

    def _stop(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for pipe in (process.stdin, process.stdout):
            if pipe is not None:
                with contextlib.suppress(OSError, ValueError):
                    pipe.close()

    def _call(self, operation: str, **payload: object) -> dict[str, object]:
        with self._lock:
            for attempt in range(2):
                try:
                    process = self._start()
                    self._sequence += 1
                    reply = self._exchange(
                        process,
                        {
                            "id": self._sequence,
                            "operation": operation,
                            **payload,
                        },
                        self.request_timeout,
                    )
                    if reply.get("id") != self._sequence:
                        raise _WorkerLost("Out-of-order MLX worker response")
                    if reply.get("ok") is not True:
                        raise ValueError("MLX worker rejected the extraction")
                    result = object_dict(reply.get("result"))
                    self._rss(result)
                    return result
                except (_WorkerLost, OSError):
                    self._stop()
                    if attempt:
                        raise
                    self.telemetry.restarts += 1
        raise AssertionError("Unreachable")

    def extract_turn(self, text: str, *, speaker: str = "", timestamp: str = "") -> list[str]:
        started = monotonic()
        self.telemetry.calls += 1
        try:
            result = self._call("extract_turn", text=text, speaker=speaker, timestamp=timestamp)
            entities = result.get("entities")
            if not isinstance(entities, list):
                raise ValueError("Missing MLX entities")
            topics = result.get("topics")
            terms = grounded_terms(
                [*entities, *(topics if isinstance(topics, list) else [])], text, speaker
            )
            if terms:
                return terms
            fallback_terms = extract_entities(text, speaker=speaker)
            if fallback_terms:
                self.telemetry.fallback_count += 1
            return fallback_terms
        except (ValueError, _WorkerLost, OSError):
            self.telemetry.fallback_count += 1
            fallback: list[str] = extract_entities(text, speaker=speaker)
            return fallback
        finally:
            self.telemetry.elapsed_seconds += monotonic() - started

    def extract_session(
        self,
        turns: Sequence[SessionTurn],
        *,
        scope: str,
        session_id: str,
    ) -> ConsolidationPlan:
        if not turns:
            return ConsolidationPlan(scope, session_id, {}, [], [])
        started = monotonic()
        self.telemetry.calls += 1
        try:
            result = self._call(
                "consolidate_session",
                scope=scope,
                session_id=session_id,
                turns=[asdict(turn) for turn in turns],
            )
            raw = object_dict(result.get("plan"))
            plan = _plan(raw, turns, scope, session_id)
            windows = result.get("windows")
            if type(windows) is int and windows >= 0:
                self.telemetry.windows += windows
            grounded, used = _ground_plan(plan, turns, fallback=True)
            if used or result.get("fallback_used") is True:
                self.telemetry.fallback_count += 1
            return grounded
        except (ValueError, _WorkerLost, OSError):
            self.telemetry.fallback_count += 1
            return _ground_plan(
                ConsolidationPlan(scope, session_id, {}, [], []),
                turns,
                fallback=True,
            )[0]
        finally:
            self.telemetry.elapsed_seconds += monotonic() - started

    def close(self) -> None:
        with self._lock:
            try:
                if self._process is not None and self._process.poll() is None:
                    self._sequence += 1
                    self._exchange(
                        self._process,
                        {"id": self._sequence, "operation": "shutdown"},
                        2,
                    )
                    self._process.wait(timeout=2)
            except (_WorkerLost, OSError, subprocess.TimeoutExpired):
                pass
            finally:
                self._stop()

    def __enter__(self) -> LocalMlxMemoryExtractor:
        return self

    def __exit__(
        self,
        _type: type[BaseException] | None,
        _value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self.close()


class DeepSeekSessionExtractor:
    def __init__(
        self,
        client: ChatClient | None = None,
        *,
        api_key: str = "",
        base_url: str = "https://api.deepseek.com",
        model: str = "deepseek-flash",
        on_usage: Callable[[DeepSeekUsage], None] | None = None,
    ) -> None:
        if client is None:
            if not api_key:
                raise ValueError("DeepSeek API key is required")
            client = importlib.import_module("openai").OpenAI(
                api_key=api_key,
                base_url=base_url,
                max_retries=0,
                timeout=75.0,
            )
        self.client = client
        self.model = model
        self.on_usage = on_usage
        self.telemetry = ExtractionTelemetry()

    def _extract_window(
        self,
        window: Sequence[SessionTurn],
        scope: str,
        session_id: str,
        *,
        splits_remaining: int = 2,
        extra_instruction: str = "",
        assistant_replies: Mapping[str, str] | None = None,
    ) -> list[dict[str, object]]:
        # Provenance IDs are needed for local commit validation only.
        turns = [
            {key: value for key, value in asdict(turn).items() if key != "source_event_ids"}
            for turn in window
        ]
        if assistant_replies:
            for turn, payload in zip(window, turns, strict=True):
                reply = assistant_replies.get(turn.source_id, "").strip()
                if reply and not contains_secret(reply):
                    payload["assistant_reply"] = reply[:240]
        self.telemetry.calls += 1
        response = self.client.chat.completions.create(
            model=self.model,
            temperature=0.0,
            response_format={"type": "json_object"},
            max_tokens=6144,
            extra_body={"thinking": {"type": "disabled"}},
            messages=[
                {"role": "system", "content": session_system_for_turns(turns) + extra_instruction},
                {
                    "role": "user",
                    "content": session_material(turns, scope=scope, session_id=session_id),
                },
            ],
        )
        response_usage = getattr(response, "usage", None)
        dump: Callable[[], object] | None = getattr(response_usage, "model_dump", None)
        usage = DeepSeekUsage.from_response(dump() if callable(dump) else response_usage)
        self.telemetry.usage.add(usage)
        if self.on_usage is not None:
            self.on_usage(usage)

        try:
            choices = getattr(response, "choices", None)
            if not isinstance(choices, (list, tuple)) or not choices:
                raise ValueError("DeepSeek returned no choices")
            choice = choices[0]
            if getattr(choice, "finish_reason", None) == "length":
                raise ValueError("DeepSeek truncated the session JSON")
            content = getattr(getattr(choice, "message", None), "content", None)
            if not isinstance(content, str):
                raise ValueError("DeepSeek returned no JSON text")
            extracted = _plan(json_object_from_text(content), window, scope, session_id)
        except ValueError:
            if len(window) > 1 and splits_remaining > 0:
                mid = len(window) // 2
                return [
                    *self._extract_window(
                        window[:mid],
                        scope,
                        session_id,
                        splits_remaining=splits_remaining - 1,
                        assistant_replies=assistant_replies,
                    ),
                    *self._extract_window(
                        window[mid:],
                        scope,
                        session_id,
                        splits_remaining=splits_remaining - 1,
                        assistant_replies=assistant_replies,
                    ),
                ]
            if not extra_instruction:
                return self._extract_window(
                    window,
                    scope,
                    session_id,
                    splits_remaining=splits_remaining,
                    assistant_replies=assistant_replies,
                    extra_instruction=(
                        " Return exactly one complete valid JSON object without commentary."
                    ),
                )
            raise

        self.telemetry.windows += 1
        return [asdict(extracted)]

    def extract_session(
        self,
        turns: Sequence[SessionTurn],
        *,
        scope: str,
        session_id: str,
        assistant_replies: Mapping[str, str] | None = None,
    ) -> ConsolidationPlan:
        started = monotonic()
        windows: list[dict[str, object]] = []
        try:
            for window in batched(turns, 24):
                windows.extend(self._extract_window(
                    window, scope, session_id, assistant_replies=assistant_replies,
                ))
            plan = _plan(merge_windows(windows), turns, scope, session_id)
            return _ground_plan(plan, turns, fallback=False)[0]
        finally:
            self.telemetry.elapsed_seconds += monotonic() - started
