"""Schedule grounded session consolidation after durable memory admission."""

import asyncio
import hashlib
import inspect
import json
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from typing import TypedDict, cast

from boxagent.domain.memory.consolidation import (
    AssistantReplySessionExtractor,
    ConsolidationBackend,
    ConsolidationDeferred,
    ConsolidationPlan,
    ConsolidationRecord,
    ConsolidationStateStore,
    SessionExtractor,
    SessionTurn,
)
from boxagent.domain.memory.contracts import MemoryJobStore, MemoryLog

logger = logging.getLogger(__name__)
_DEFER_SECONDS = 1.0
_PENDING_WRITES = {"pending", "running", "retry_wait"}


class ConsolidationHealth(TypedDict):
    enabled: bool
    pending_sessions: int
    active: bool
    failed_sessions: int
    error: str


@dataclass(frozen=True)
class _Prepared:
    plan: ConsolidationPlan
    turns: tuple[SessionTurn, ...]
    signatures: tuple[str, ...]


@dataclass
class _Work:
    ready_at: float
    prepared: _Prepared | None = None


def _source_signatures(turns: Sequence[SessionTurn]) -> tuple[str, ...]:
    return tuple(
        hashlib.sha256(json.dumps(asdict(turn), ensure_ascii=False, sort_keys=True)
                       .encode()).hexdigest()
        for turn in turns
    )


class MemoryConsolidationCoordinator:
    """Run one extraction at a time and give foreground worker requests priority."""

    def __init__(
        self, backend: ConsolidationBackend, jobs: MemoryJobStore,
        store: ConsolidationStateStore, *, extractor: SessionExtractor | None,
        extractor_model: str, prompt_version: str, idle_seconds: float,
        min_turns: int, log: MemoryLog, stop_extractor: Callable[[], None] | None = None,
        assistant_reply_loader: Callable[
            [str, Sequence[SessionTurn]], Awaitable[dict[str, str]]
        ] | None = None,
    ) -> None:
        self._backend = backend
        self._jobs = jobs
        self._store = store
        self._extractor = extractor
        self._model = extractor_model
        self._version = prompt_version
        self._idle_seconds = idle_seconds
        self._min_turns = min_turns
        self._log = log
        self._stop_extractor = stop_extractor
        self._assistant_reply_loader = assistant_reply_loader
        self._records: dict[tuple[str, str], ConsolidationRecord] = {}
        self._pending: dict[tuple[str, str], _Work] = {}
        self._state_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._runner: asyncio.Task[None] | None = None
        self._active: asyncio.Task[None] | None = None
        self._extraction: asyncio.Task[ConsolidationPlan] | None = None
        self._closed = False
        self._error = ""

    async def start(self) -> None:
        if self._runner is not None or self._closed:
            return
        try:
            self._records = {(row.scope, row.session_id): row for row in await self._store.load()}
        except (OSError, ValueError, KeyError, TypeError):
            self._error = "state_load_failed"
            self._warn(self._error)
            return
        for key, record in self._records.items():
            if self._extractor is not None or record.error != "missing_api_key":
                self._arm(key)
        self._runner = asyncio.create_task(self._run(), name="memory-session-consolidation")

    def _arm(self, key: tuple[str, str]) -> None:
        self._pending[key] = _Work(asyncio.get_running_loop().time() + self._idle_seconds)
        self._wake.set()

    def note_session_activity(self, session_id: str) -> None:
        """Debounce new writes for sessions that have an admitted turn."""
        key = ("default", session_id)
        if not self._closed and key in self._records:
            self._arm(key)

    async def notify_session_activity(self, session_id: str, *, scope: str = "default") -> None:
        if not session_id or self._closed or self._runner is None:
            return
        key = (scope, session_id)
        async with self._state_lock:
            if key not in self._records and not await self._write(ConsolidationRecord(*key)):
                return
        if not self._closed:
            self._arm(key)

    async def notify_deleted_sources(self, deleted: object) -> None:
        if not isinstance(deleted, list):
            return
        sessions: set[tuple[str, str]] = set()
        for item in deleted:
            if (isinstance(item, dict) and isinstance(metadata := item.get("metadata"), dict)
                    and metadata.get("source") != "visual_memory"
                    and isinstance(session := metadata.get("session_id"), str) and session):
                raw_scope = metadata.get("scope")
                if not raw_scope and metadata.get("dia_id"):
                    raw_scope = metadata.get("source")
                scope = " ".join(raw_scope.split()) if isinstance(raw_scope, str) else ""
                sessions.add((scope or "default", session))
        for scope, session in sessions:
            await self.notify_session_activity(session, scope=scope)

    async def _write(self, record: ConsolidationRecord) -> bool:
        updated = {**self._records, (record.scope, record.session_id): record}
        try:
            await self._store.save(list(updated.values()))
        except OSError:
            self._error = "state_save_failed"
            self._warn(self._error)
            return False
        self._records = updated
        self._error = ""
        return True

    def _warn(self, code: str, *, session_id: str = "") -> None:
        logger.warning("memory_consolidation_failed", extra={"memory_error": code})
        self._log("memory_consolidation_failed", error=code, session_id=session_id)

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while not self._closed:
            self._wake.clear()
            if not self._pending:
                await self._wake.wait()
                continue
            key = min(self._pending, key=lambda candidate: self._pending[candidate].ready_at)
            work = self._pending[key]
            delay = work.ready_at - loop.time()
            if delay > 0:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=delay)
                continue
            self._active = asyncio.create_task(self._attempt(key, work))
            try:
                await self._active
            finally:
                self._active = None

    async def _check_idle(self, session_id: str) -> None:
        if (not self._backend.consolidation_available()
                or any(job.session_id == session_id
                       for job in await self._jobs.jobs(statuses=_PENDING_WRITES))
                or not self._backend.consolidation_available()):
            raise ConsolidationDeferred()

    async def _attempt(self, key: tuple[str, str], work: _Work) -> None:
        _, session_id = key
        try:
            await self._check_idle(session_id)
            if self._closed or self._pending.get(key) is not work:
                return
            await self._consolidate(key, work)
        except ConsolidationDeferred:
            work.ready_at = asyncio.get_running_loop().time() + _DEFER_SECONDS
            return
        except asyncio.CancelledError:
            if not self._closed:
                raise
        except Exception as exc:
            code = "timeout" if isinstance(exc, TimeoutError) else "consolidation_failed"
            await self._record_failure(key, code)
        if self._pending.get(key) is work:
            del self._pending[key]

    async def _record_failure(self, key: tuple[str, str], code: str) -> None:
        self._warn(code, session_id=key[1])
        async with self._state_lock:
            await self._write(replace(self._records[key], error=code))

    async def _consolidate(self, key: tuple[str, str], work: _Work) -> None:
        scope, session_id = key
        record = self._records[key]
        if work.prepared is None:
            turns = tuple(await self._backend.session_turns(scope, session_id))
            if self._closed or self._pending.get(key) is not work:
                return
            signatures = await asyncio.to_thread(_source_signatures, turns)
            eligible = len(turns) >= self._min_turns
            if ((record.consolidated_at is not None or not eligible)
                    and record.extractor_model == self._model
                    and record.prompt_version == self._version
                    and record.source_signatures == signatures
                    and not record.error):
                return
            if not eligible:
                await self._record_success(key, signatures, record.revision, consolidated=False)
                return
            if self._extractor is None:
                await self._record_failure(key, "missing_api_key")
                return
            await self._check_idle(session_id)
            if self._closed or self._pending.get(key) is not work:
                return
            self._extraction = asyncio.create_task(
                self._extract(self._extractor, turns, scope, session_id)
            )
            try:
                plan = await self._extraction
            finally:
                self._extraction = None
            if (plan.scope, plan.session_id) != key:
                raise ValueError("Extractor returned a different session")
            work.prepared = _Prepared(plan, turns, signatures)
        await self._check_idle(session_id)
        if self._closed or self._pending.get(key) is not work:
            return
        prepared = work.prepared
        summary = await self._backend.consolidate_session(
            prepared.plan, prepared.turns, idle_only=True,
        )
        await self._record_success(key, prepared.signatures, summary["revision"])
        self._log("memory_consolidation_completed", session_id=session_id, **summary)

    async def _extract(
        self, extractor: SessionExtractor, turns: Sequence[SessionTurn],
        scope: str, session_id: str,
    ) -> ConsolidationPlan:
        if not self._backend.consolidation_available():
            raise ConsolidationDeferred()
        if self._assistant_reply_loader is not None:
            try:
                inspect.signature(extractor.extract_session).bind_partial(assistant_replies={})
            except (TypeError, ValueError):
                pass
            else:
                try:
                    replies = await self._assistant_reply_loader(session_id, turns)
                except Exception as exc:
                    logger.warning(
                        "consolidation reply context unavailable: %s", type(exc).__name__,
                    )
                    replies = {}
                if not self._backend.consolidation_available():
                    raise ConsolidationDeferred()
                return await asyncio.to_thread(
                    cast(AssistantReplySessionExtractor, extractor).extract_session,
                    turns, scope=scope, session_id=session_id, assistant_replies=replies,
                )
        return await asyncio.to_thread(
            extractor.extract_session, turns, scope=scope, session_id=session_id
        )

    async def _record_success(
        self, key: tuple[str, str], signatures: tuple[str, ...], revision: int | None,
        *, consolidated: bool = True,
    ) -> None:
        async with self._state_lock:
            await self._write(ConsolidationRecord(
                *key, self._model, self._version, signatures, revision,
                time.time() if consolidated else None,
            ))

    def health(self) -> ConsolidationHealth:
        return {
            "enabled": True,
            "pending_sessions": len(self._pending),
            "active": self._active is not None,
            "failed_sessions": sum(bool(record.error) for record in self._records.values()),
            "error": self._error,
        }

    async def drain_active(self) -> None:
        if self._active is not None:
            await asyncio.shield(self._active)

    async def close(self) -> None:
        self._closed = True
        self._pending.clear()
        self._wake.set()
        if self._stop_extractor is not None:
            self._stop_extractor()
        if self._extraction is not None:
            self._extraction.cancel()
        if self._runner is not None:
            await self._runner
            self._runner = None
