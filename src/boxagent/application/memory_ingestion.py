"""Durable asynchronous Jev-Mem admission orchestration."""

import asyncio
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TypedDict

from boxagent.application.memory_admission import (
    AdmissionListener,
    AdmissionRole,
    JsonAdmissionHistoryStore,
    admission_number,
    admission_signals,
    sanitize_admission,
)
from boxagent.domain.conversation.contracts import SessionStore
from boxagent.domain.conversation.models import ProductEvent
from boxagent.domain.memory.contracts import BackendRecord, MemoryJobStore, MemoryLog
from boxagent.domain.memory.models import (
    MemoryIngestionCounts,
    MemoryIngestionJob,
    TaskMemoryResult,
)
from boxagent.domain.memory.policy import redact_memory_source
from boxagent.domain.memory.service import MemoryService

logger = logging.getLogger(__name__)


class IngestionHealth(TypedDict):
    closed: bool
    active_jobs: int
    job_statuses: dict[str, int]


class MemoryIngestionCoordinator:
    version = "jev-observation-v1"
    assistant_version = "jev-assistant-v1"

    def __init__(
        self, conversation_store: SessionStore, job_store: MemoryJobStore, *,
        service: MemoryService, max_attempts: int = 3, retry_base_seconds: float = 1.0,
        log: MemoryLog | None = None,
        on_admitted: Callable[[str], Awaitable[None]] | None = None,
        admission_store: JsonAdmissionHistoryStore | None = None,
        on_admission: AdmissionListener | None = None,
    ) -> None:
        self.conversation_store = conversation_store
        self.job_store = job_store
        self._service = service
        self.max_attempts = max_attempts
        self.retry_base_seconds = retry_base_seconds
        self._on_admitted = on_admitted
        self._admission_store = admission_store
        self._on_admission = on_admission
        self.log = log or (lambda *_args, **_kwargs: None)
        self.tasks: set[asyncio.Task[None]] = set()
        self.task_result_writes: dict[str, asyncio.Task[None]] = {}
        self.active_job_ids: set[str] = set()
        self.session_locks: dict[str, asyncio.Lock] = {}
        self.closed = False

    async def start(self) -> None:
        self.closed = False
        await self.job_store.start()
        recoverable = await self.job_store.jobs(
            statuses={"pending", "running", "retry_wait", "failed"})
        for job in recoverable:
            if job.attempts < self.max_attempts:
                self._schedule(job)

    async def user_message_committed(
        self, *, session_id: str, interaction_id: str, event: ProductEvent, source_hash: str
    ) -> None:
        await self._enqueue(session_id, interaction_id, source_hash, self.version)

    async def interaction_finalized(
        self, *, session_id: str, interaction_id: str, source_hash: str,
    ) -> None:
        if self._service.admits_assistant_replies:
            await self._enqueue(session_id, interaction_id, source_hash, self.assistant_version)

    async def _enqueue(
        self, session_id: str, interaction_id: str, source_hash: str, version: str,
    ) -> None:
        if self.closed:
            return
        job = await self.job_store.enqueue_job(
            session_id=session_id, interaction_id=interaction_id,
            source_hash=source_hash, admission_version=version)
        if (job.status in {"pending", "running", "retry_wait", "failed"}
                and job.attempts < self.max_attempts):
            self._schedule(job)

    def task_completed(self, result: TaskMemoryResult) -> None:
        if self.closed or result.task_id in self.task_result_writes:
            return
        task = asyncio.create_task(self._record_task_result(result), name="boxagent-task-memory")
        self.task_result_writes[result.task_id] = task

        def completed(_: asyncio.Task[None]) -> None:
            self.task_result_writes.pop(result.task_id, None)

        task.add_done_callback(completed)

    async def _record_task_result(self, task: TaskMemoryResult) -> None:
        lock = self.session_locks.setdefault(task.session_id, asyncio.Lock())
        try:
            async with lock:
                result = await self._service.record_task_result(task)
                if result.get("admitted") or result.get("rejected"):
                    await self._record_admission(
                        task.source_event_id, task.session_id, task.source_event_id, task.summary,
                        result, role="task", admitted=bool(result.get("admitted")),
                    )
        except Exception as exc:
            logger.warning("task result memory write failed: %s", type(exc).__name__)

    def _schedule(self, job: MemoryIngestionJob) -> None:
        if job.job_id in self.active_job_ids:
            return
        self.active_job_ids.add(job.job_id)
        task = asyncio.create_task(self._run(job))
        self.tasks.add(task)

        def completed(done: asyncio.Task[None]) -> None:
            self.tasks.discard(done)
            self.active_job_ids.discard(job.job_id)
        task.add_done_callback(completed)

    async def _run(self, initial: MemoryIngestionJob) -> None:
        lock = self.session_locks.setdefault(initial.session_id, asyncio.Lock())
        async with lock:
            current = initial
            while not self.closed and current.attempts < self.max_attempts:
                delay = max(0.0, float(current.next_retry_at or 0) - time.time())
                if delay:
                    await asyncio.sleep(delay)
                running = replace(
                    current, status="running", attempts=current.attempts + 1,
                    updated_at=time.time(), error="", next_retry_at=None)
                await self.job_store.update_job(running)
                try:
                    result = await self._ingest(running)
                except asyncio.CancelledError:
                    await self.job_store.update_job(replace(
                        running, status="pending", updated_at=time.time(),
                        error="worker_cancelled", next_retry_at=None))
                    raise
                except Exception as exc:  # noqa: BLE001 - persist arbitrary provider failures
                    error = redact_memory_source(
                        f"{type(exc).__name__}: {exc}")[:500]
                    if running.attempts >= self.max_attempts:
                        current = replace(
                            running, status="failed", updated_at=time.time(),
                            error=error, next_retry_at=None)
                    else:
                        retry_at = time.time() + self.retry_base_seconds * (
                            2 ** (running.attempts - 1))
                        current = replace(
                            running, status="retry_wait", updated_at=time.time(),
                            error=error, next_retry_at=retry_at)
                    await self.job_store.update_job(current)
                    self.log(
                        "memory_ingestion_retry"
                        if current.status == "retry_wait"
                        else "memory_ingestion_failed",
                        job_id=current.job_id,
                        session_id=current.session_id,
                        interaction_id=current.interaction_id,
                        attempts=current.attempts,
                        next_retry_at=current.next_retry_at,
                        error=type(exc).__name__,
                    )
                    continue
                if (running.admission_version != self.assistant_version and result["admitted"] > 0
                        and self._on_admitted is not None):
                    # Persist the consolidation receipt before marking delivery done.
                    # A restart can replay this job if it stops between those writes.
                    await self._on_admitted(running.session_id)
                terminal = replace(
                    running,
                    status="skipped" if result["observation_count"] == 0 else "completed",
                    updated_at=time.time(), result=dict(result), next_retry_at=None)
                await self.job_store.update_job(terminal)
                self.log("memory_ingestion_completed", job_id=terminal.job_id,
                         session_id=terminal.session_id,
                         interaction_id=terminal.interaction_id, **result)
                return

    async def _ingest(self, job: MemoryIngestionJob) -> MemoryIngestionCounts:
        events = [event for event in await self.conversation_store.read_events(job.session_id)
                  if event.interaction_id == job.interaction_id]
        user = next((event for event in events if event.type == "message.final"
                     and event.role == "user" and event.content), None)
        if user is None or not user.content:
            return self._empty_counts()
        role: AdmissionRole = "user"
        target = user
        if job.admission_version == self.assistant_version:
            # The finalization hash pins the exact terminal event across recovery.
            terminal = next((event for event in events if event.type == "interaction.finalized"
                             and hashlib.sha256(f"{user.event_id}:{event.event_id}".encode())
                             .hexdigest() == job.source_hash), None)
            if terminal is None or terminal.task_id:
                return self._empty_counts()
            reply = next((event for event in reversed(events)
                          if user.sequence < event.sequence < terminal.sequence
                          and event.type == "message.final" and event.role == "assistant"
                          and event.content and event.content.strip()), None)
            if reply is None or not reply.content:
                return self._empty_counts()
            role, target = "assistant", reply
            result = await self._service.observe_assistant_message(
                reply.content, user_text=user.content, session_id=job.session_id,
                interaction_id=job.interaction_id, source_event_id=reply.event_id,
                occurred_at=reply.occurred_at,
                completed=terminal.status in {"succeeded", "completed"},
            )
        else:
            result = await self._service.observe_user_message(
                user.content, session_id=job.session_id, interaction_id=job.interaction_id,
                source_event_id=user.event_id, occurred_at=user.occurred_at, channel=user.source,
            )
        counts = self._empty_counts()
        counts["observation_count"] = 1
        counts["admitted"] = int(result.get("admitted") or 0)
        counts["rejected"] = int(result.get("rejected") or 0)
        reason = result.get("reason")
        if isinstance(reason, str) and reason:
            counts["reason"] = reason
        if counts["admitted"] or counts["rejected"]:
            await self._record_admission(
                job.job_id, job.session_id, target.event_id, target.content or "", result,
                role=role, admitted=counts["admitted"] > 0,
            )
        return counts

    async def _record_admission(
        self, job_id: str, session_id: str, source_event_id: str, content: str,
        result: BackendRecord, *, role: AdmissionRole, admitted: bool,
    ) -> None:
        if self._admission_store is None and self._on_admission is None:
            return
        decisions = result.get("decisions")
        if not isinstance(decisions, list):
            decisions = []
        decision = next((row for row in decisions if isinstance(row, dict)
                         and row.get("source_event_id") in ("", source_event_id)), {})
        reason = result.get("reason") or decision.get("reason")
        memory_id = decision.get("memory_id") if admitted else ""
        fallback_reason = "admitted" if admitted else "unknown"
        record = sanitize_admission({
            "job_id": job_id, "status": "admitted" if admitted else "rejected", "role": role,
            "occurred_at": time.time(), "session_id": session_id,
            "source_event_id": source_event_id, "content": content,
            "memory_id": memory_id if isinstance(memory_id, str) else "",
            "score": admission_number(decision.get("score")),
            "reason": reason if isinstance(reason, str) else fallback_reason,
            "signals": admission_signals(decision.get("signals")),
        })
        if self._admission_store is not None:
            try:
                record = await self._admission_store.upsert(record)
            except Exception as exc:
                logger.warning("memory admission history write failed: %s", type(exc).__name__)
        if self._on_admission is not None:
            try:
                self._on_admission(record)
            except Exception as exc:
                logger.warning("memory admission listener failed: %s", type(exc).__name__)

    @staticmethod
    def _empty_counts() -> MemoryIngestionCounts:
        return {"observation_count": 0, "admitted": 0, "rejected": 0}

    async def drain(self) -> None:
        while self.tasks or self.task_result_writes:
            await asyncio.gather(
                *self.tasks, *self.task_result_writes.values(), return_exceptions=True,
            )

    async def health(self) -> IngestionHealth:
        jobs = await self.job_store.jobs()
        statuses: dict[str, int] = {}
        for job in jobs:
            statuses[job.status] = statuses.get(job.status, 0) + 1
        return {
            "closed": self.closed,
            "active_jobs": len(self.tasks) + len(self.task_result_writes),
            "job_statuses": statuses,
        }

    async def close(self) -> None:
        self.closed = True
        for task in tuple(self.tasks):
            task.cancel()
        await self.drain()
