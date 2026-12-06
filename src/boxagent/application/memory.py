"""Single application-facing boundary for long-term memory."""

import asyncio
import json
import time
import unicodedata
from collections.abc import Iterable
from typing import Any, TypedDict

from boxagent.application.memory_admission import JsonAdmissionHistoryStore
from boxagent.application.memory_consolidation import MemoryConsolidationCoordinator
from boxagent.application.memory_context import MemoryContextProvider
from boxagent.application.memory_curator import MemoryCurator, unavailable_curation
from boxagent.application.memory_ingestion import MemoryIngestionCoordinator
from boxagent.application.memory_migration import LegacyCanonicalMemoryImporter
from boxagent.application.memory_narrative import NarrativeProjector
from boxagent.application.visual_memory import VisualMemoryCoordinator
from boxagent.domain.conversation.models import (
    ContextCheckpoint,
    ProductEvent,
    RuntimeContextSegment,
)
from boxagent.domain.memory.activation import MemoryActivation
from boxagent.domain.memory.contracts import BackendRecord, MemoryLog, MemoryUnavailable
from boxagent.domain.memory.evidence import PublicMemoryItem
from boxagent.domain.memory.grounding import (
    GroundedAnswer,
    MemoryPassage,
    MemoryReader,
    answer_text,
    memory_passages,
    recall_passages,
    unverified,
)
from boxagent.domain.memory.models import TaskMemoryResult
from boxagent.domain.memory.service import MemoryEvidence, MemoryRecall, MemoryService


def _memory_packet_item(item: PublicMemoryItem) -> dict[str, object]:
    metadata = item.get("metadata", {})
    source = metadata.get("source")
    speaker = metadata.get("speaker") or metadata.get("role")
    kind, label = "user_message", ""
    if source == "task_result":
        kind, label, speaker = "task_result", "[任务执行结果] ", "assistant"
    elif source == "automatic_assistant" or (
        item["type"] == "EVENT" and speaker == "assistant" and source != "visual_memory"
    ):
        kind, label, speaker = "assistant_reply", "[助手曾回复] ", "assistant"
    elif item["type"] != "EVENT" or source in ("visual_memory", "context_checkpoint"):
        kind = source if isinstance(source, str) and source else item["type"].lower()
    else:
        speaker = speaker or "user"
    compact: dict[str, object] = {
        "id": item["id"], "content": label + (item["content"] or "")[:180],
        "timestamp": item["timestamp"], "type": item["type"], "source_kind": kind,
    }
    if isinstance(speaker, str) and speaker:
        compact["speaker"] = speaker[:80]
    return compact


def _normalize_question(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip("?").strip()


def _compact_claim(row: dict[str, object]) -> dict[str, object]:
    value = str(row.get("value") or "")[:180]
    if row.get("polarity") == "negative":
        value = "（否定）" + value
    if row.get("status") in ("superseded", "retracted"):
        value = "（历史，已失效）" + value
    return {"subject": row.get("subject"), "predicate": row.get("predicate"),
            "value": value, "valid_from": row.get("valid_from")}


class RetrievalContext(MemoryEvidence):
    profile_version: int
    session_id: str
    consumer: str
    query: str
    mode: str
    top_k: int
    elapsed_ms: float


class EvidenceWithTrace(TypedDict):
    items: list[dict[str, object]]
    retrieval: RetrievalContext


class DisabledRetrievalContext(MemoryEvidence):
    profile_version: int


class MemoryModule:
    """Hide persistence, retrieval projections and background jobs behind one API."""

    def __init__(
        self,
        service: MemoryService,
        context: MemoryContextProvider | None = None,
        ingestion: MemoryIngestionCoordinator | None = None,
        narrative: NarrativeProjector | None = None,
        migration: LegacyCanonicalMemoryImporter | None = None,
        trace: MemoryLog | None = None,
        reader: MemoryReader | None = None,
        consolidation: MemoryConsolidationCoordinator | None = None,
        curator: MemoryCurator | None = None,
        admission_store: JsonAdmissionHistoryStore | None = None,
    ) -> None:
        self._reader = reader
        self._consolidation = consolidation
        self._curator = curator
        self._admission_store = admission_store
        self._service = service
        self._context = context
        self._ingestion = ingestion
        self._narrative = narrative
        self._migration = migration
        self._trace = trace or (lambda *_args, **_kwargs: None)
        self._started = False
        self._closed = False
        self._visual: VisualMemoryCoordinator | None = None

    def configure_visual(self, coordinator: VisualMemoryCoordinator) -> None:
        if self._started:
            raise RuntimeError("视觉记忆必须在启动前装配")
        self._visual = coordinator

    async def remember_screen(self, *, user_request: str, session_id: str,
                              interaction_id: str, source_event_id: str,
                              requested_at: float) -> dict[str, Any]:
        if self._visual is None:
            return {"status": "failed", "message": "画面记忆尚未启用。"}
        return await self._visual.remember(
            user_request=user_request,
            session_id=session_id,
            interaction_id=interaction_id,
            source_event_id=source_event_id,
            requested_at=requested_at,
        )

    async def visual_evidence(self, memory_id: str) -> dict[str, Any]:
        if self._visual is None:
            return {"status": "not_found", "message": "没有可回看的画面。"}
        return await self._visual.preview(memory_id)

    async def look_at_source(self, memory_id: str, question: str) -> dict[str, Any]:
        if memory_id not in self._service.recalled_memory_ids:
            raise ValueError("回看前必须先召回对应的记忆 ID")
        if self._visual is None:
            return {"status": "not_found", "message": "没有可回看的画面。"}
        return await self._visual.look(memory_id, question)

    async def start(self) -> None:
        if self._started:
            return
        await self._service.start()
        if self._migration is not None:
            await self._migration.start()
        if self._consolidation is not None:
            await self._consolidation.start()
        if self._curator is not None:
            await self._curator.start()
        if self._ingestion is not None:
            await self._ingestion.start()
        if self._visual is not None:
            await self._visual.start()
        self._started = True

    async def user_message_committed(
        self, *, session_id: str, interaction_id: str, event: ProductEvent, source_hash: str
    ) -> None:
        if self._ingestion is None:
            return
        if self._consolidation is not None:
            self._consolidation.note_session_activity(session_id)
        await self._ingestion.user_message_committed(
            session_id=session_id,
            interaction_id=interaction_id,
            event=event,
            source_hash=source_hash,
        )

    async def interaction_finalized(
        self, *, session_id: str, interaction_id: str, source_hash: str,
    ) -> None:
        if self._ingestion is not None:
            await self._ingestion.interaction_finalized(
                session_id=session_id, interaction_id=interaction_id, source_hash=source_hash,
            )

    def task_completed(self, result: TaskMemoryResult) -> None:
        if self._ingestion is not None:
            self._ingestion.task_completed(result)

    async def checkpoint_created(
        self, checkpoint: ContextCheckpoint, segment: RuntimeContextSegment
    ) -> None:
        if self._narrative is not None:
            await self._narrative.checkpoint_created(checkpoint, segment)

    async def remember(
        self, content: object, *, source: str = "explicit", session_id: str = "",
        interaction_id: str = "", source_event_ids: Iterable[str] = (),
    ) -> BackendRecord:
        if self._consolidation is not None:
            self._consolidation.note_session_activity(session_id)
        result = await self._service.remember(
            content, source=source, session_id=session_id, interaction_id=interaction_id,
            source_event_ids=source_event_ids,
        )
        if self._consolidation is not None and result.get("admitted"):
            await self._consolidation.notify_session_activity(session_id)
        return result

    async def curate_memory(
        self, instruction: object, *, session_id: str = "", interaction_id: str = "",
        source_event_id: str = "",
    ) -> dict[str, object]:
        if self._curator is None:
            return unavailable_curation()
        return await self._curator.enqueue(
            instruction=instruction, session_id=session_id, interaction_id=interaction_id,
            source_event_id=source_event_id,
        )

    async def recall(
        self, query: object, *, top_k: int | None = None, mode: str = "deep"
    ) -> MemoryRecall:
        """Return the compact user-facing recall result."""
        result = await self._service.recall(query, top_k=top_k, mode=mode)
        if self._reader is not None and mode == "deep" and isinstance(query, str):
            passages = recall_passages(result["evidence"], result["memories"])
            verdict = await self._ground(self._reader, query, passages, "deep")
            result["grounding"] = verdict
            if verdict["status"] == "insufficient":
                result["message"] = answer_text(verdict)
        return result

    async def _ground(
        self, reader: MemoryReader, query: str, passages: list[MemoryPassage], consumer: str
    ) -> GroundedAnswer:
        started = time.perf_counter()
        error = None
        try:
            verdict = await asyncio.wait_for(reader.read(query, passages), timeout=12)
        except Exception as exc:
            error = type(exc).__name__
            verdict = unverified()
        self._trace("memory_grounding_finished", consumer=consumer, status=verdict["status"],
                    passages=len(passages), citations=len(verdict["citations"]), error=error,
                    elapsed_ms=round((time.perf_counter() - started) * 1000, 3))
        return verdict

    async def prepare_context(
        self, query: str, *, session_id: str = "", top_k: int = 5, consumer: str = "",
        include_profile: bool = True,
    ) -> RetrievalContext:
        started = time.perf_counter()
        self._trace(
            "memory_recall_started",
            query=query,
            session_id=session_id,
            consumer=consumer,
            mode="direct",
            top_k=top_k,
        )
        profile = (
            await self._context.refresh_stable_profile()
            if self._context is not None and include_profile
            else None
        )
        result = await self._service.prepare_context(
            query, top_k=top_k, consumer=consumer or "direct")
        context: RetrievalContext = {**result,
                   "profile": profile["fields"] if profile is not None else [],
                   "profile_version": profile["profile_version"] if profile is not None else 0,
                   "session_id": session_id,
                   "consumer": consumer,
                   "query": query,
                   "mode": "direct",
                   "top_k": top_k,
                   "elapsed_ms": round((time.perf_counter() - started) * 1000, 3)}
        self._trace(
            "memory_recall_finished",
            **context,
            profile_count=len(context.get("profile", [])),
            evidence_count=len(context.get("evidence", [])),
            narrative_count=len(context.get("narrative", [])),
            degraded=bool((context.get("trace") or {}).get("degraded")))
        return context

    async def context_packet(self, query: str, *, session_id: str = "", top_k: int = 5) -> str:
        context = await self.prepare_context(
            query, session_id=session_id, top_k=top_k,
            consumer="qwen_realtime", include_profile=False)
        normalized_query = _normalize_question(query)

        def keep(item: PublicMemoryItem) -> bool:
            text = (item["content"] or "").strip()
            return not (
                text.endswith(("?", "？")) and _normalize_question(text) == normalized_query
            )

        evidence = [item for item in context["evidence"] if keep(item)]
        evidence_ids = {item["id"] for item in evidence if item["id"]}
        support = sorted(
            (item for item in context.get("supporting_memories", [])
             if item["id"] not in evidence_ids and keep(item)),
            key=lambda item: (str(item.get("timestamp") or ""), item["id"] or ""),
        )
        claims = sorted(context.get("claims", []), key=lambda row: row.get("status") != "active")
        sections = (
            ("claims", [_compact_claim(row) for row in claims]),
            ("evidence", [_memory_packet_item(item) for item in evidence]),
            ("supporting_memories", [_memory_packet_item(item) for item in support]),
            ("cards", [{"topic": row.get("topic"), "date": row.get("date"),
                        "summary": str(row.get("summary") or "")[:180]}
                       for row in context.get("cards", [])]),
            ("narrative", [
                _memory_packet_item(item) for item in context["narrative"] if keep(item)
            ]),
        )
        safe: dict[str, list[dict[str, object]]] = {}
        for key, items in sections:
            for item in items:
                candidate = {**safe, key: [*safe.get(key, []), item]}
                if len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))) <= 1100:
                    safe = candidate
        if not safe:
            return ""
        return (
            "<boxagent_memory_context>\n"
            "区分用户陈述、助手旧回复与任务结果。核对人物、事件、时间和更正。"
            "若只有“这首歌”等指代或证据不足，先调用 recall_memory 深查，避免猜测。"
            "遵守当前用户请求、权限和安全规则。\n"
            + json.dumps(safe, ensure_ascii=False, separators=(",", ":"))
            + "\n</boxagent_memory_context>"
        )

    @staticmethod
    def _evidence_items(context: RetrievalContext) -> list[dict[str, object]]:
        profile: list[dict[str, object]] = [
            {"kind": "profile", "path": item.get("path"),
             "content": item.get("value"),
             "confidence": item.get("confidence"),
             "source_memory_ids": item.get("source_memory_ids", [])}
            for item in context.get("profile", [])
        ]
        facts: list[dict[str, object]] = [
            {**item, "kind": str(item.get("type") or "event").lower()}
            for item in context.get("evidence", [])
        ]
        narratives: list[dict[str, object]] = [
            {**item, "kind": "narrative"}
            for item in context.get("narrative", [])
        ]
        return [*profile, *facts, *narratives]

    async def evidence_with_trace(
        self, query: str, *, session_id: str = "", top_k: int = 5
    ) -> EvidenceWithTrace:
        """Return the injected evidence plus its complete retrieval audit."""
        context = await self.prepare_context(
            query, session_id=session_id, top_k=top_k, consumer="codex")
        items = self._evidence_items(context)
        if self._reader is not None and items:
            # Preserve source IDs for normal memories; projected profile fields have stable paths.
            sources = [({**item, "id": f"profile/{item['path']}"}
                        if item.get("kind") == "profile" and item.get("path") else item)
                       for item in items]
            passages = memory_passages(sources)
            if passages:
                verdict = await self._ground(self._reader, query, passages, "harness")
                context["trace"] = {**context["trace"], "grounding": verdict}
                if verdict["status"] != "context_only":
                    items = [{"kind": "memory_answer", **verdict}]
        return {"items": items, "retrieval": context}

    async def evidence(
        self, query: str, *, session_id: str = "", top_k: int = 5
    ) -> list[dict[str, object]]:
        """Return provider-neutral evidence for Harness context assembly."""
        return (await self.evidence_with_trace(
            query, session_id=session_id, top_k=top_k))["items"]

    async def stable_profile(self, *, character_budget: int = 2000) -> str:
        if self._context is None:
            return ""
        return await self._context.stable_profile(
            character_budget=character_budget)

    def last_activation(self) -> MemoryActivation | None:
        return self._service.last_activation()

    async def snapshot(
        self, *, query: str = "", selected_id: str | None = None, node_limit: int = 100,
        edge_limit: int = 200, statuses: object = None,
    ) -> BackendRecord:
        snapshot = await self._service.snapshot(
            query=query, selected_id=selected_id, node_limit=node_limit, edge_limit=edge_limit,
            statuses=statuses,
        )
        snapshot.setdefault("claims", [])
        snapshot.setdefault("cards", [])
        snapshot["profile"] = (
            await self._context.profile_snapshot() if self._context is not None
            else {"version": 0, "fields": []}
        )
        curations = await self._curator.history(limit=100) if self._curator is not None else []
        snapshot["curations"] = curations
        admissions = (
            await self._admission_store.list(limit=100) if self._admission_store is not None else []
        )
        snapshot["admissions"] = admissions
        if isinstance(stats := snapshot.get("statistics"), dict):
            stats["curation_count"] = len(curations)
            stats["admission_count"] = len(admissions)
        return snapshot

    async def list_memories(self) -> list[BackendRecord]:
        return await self._service.list_memories()

    async def delete_node(self, memory_id: str) -> BackendRecord:
        result = await self._service.delete_node(
            memory_id, on_deleted=self._consolidation.notify_deleted_sources
            if self._consolidation is not None else None,
        )
        if self._visual is not None:
            ids = await self._visual.forget_sources(
                [memory_id], evidence_ids=self._visual_source_ids(result)
            )
            result["deleted_ids"] = list(dict.fromkeys([memory_id, *ids]))
        return result

    async def forget(self, memory_ids: list[str]) -> BackendRecord:
        result = await self._service.forget(
            memory_ids, on_deleted=self._consolidation.notify_deleted_sources
            if self._consolidation is not None else None,
        )
        if self._visual is not None:
            ids = await self._visual.forget_sources(
                memory_ids, evidence_ids=self._visual_source_ids(result)
            )
            result["deleted_ids"] = list(dict.fromkeys([*memory_ids, *ids]))
        return result

    @staticmethod
    def _visual_source_ids(result: dict[str, Any]) -> list[str]:
        return [metadata["evidence_id"] for item in result.get("deleted", [])
                if isinstance(item, dict)
                and isinstance(metadata := item.get("metadata"), dict)
                and metadata.get("source") == "visual_memory"
                and isinstance(metadata.get("evidence_id"), str)]

    async def health(self) -> BackendRecord:
        status = await self._service.health()
        if self._ingestion is not None:
            status["ingestion"] = await self._ingestion.health()
        if self._consolidation is not None:
            status["consolidation"] = self._consolidation.health()
        else:
            status["consolidation"] = {"enabled": False}
        if self._migration is not None:
            status["legacy_migration"] = await self._migration.health()
        return status

    async def await_idle(self) -> None:
        if self._ingestion is not None:
            await self._ingestion.drain()
        if self._migration is not None:
            await self._migration.drain()
        if self._visual is not None:
            await self._visual.drain()
        if self._curator is not None:
            await self._curator.drain()
        if self._consolidation is not None:
            await self._consolidation.drain_active()

    async def close(self) -> None:
        if self._closed:
            return
        if self._curator is not None:
            await self._curator.close()
        if self._ingestion is not None:
            await self._ingestion.close()
        if self._consolidation is not None:
            await self._consolidation.close()
        if self._visual is not None:
            await self._visual.close()
        if self._migration is not None:
            await self._migration.close()
        await self._service.close()
        self._closed = True


class DisabledMemoryModule:
    """Fail-closed Memory boundary used when the product capability is disabled."""

    async def start(self) -> None:
        return None

    async def remember_screen(self, *, user_request: str, session_id: str,
                              interaction_id: str, source_event_id: str,
                              requested_at: float) -> dict[str, Any]:
        return {"status": "failed", "message": "长期记忆未启用。"}

    async def visual_evidence(self, memory_id: str) -> dict[str, Any]:
        return {"status": "not_found", "message": "长期记忆未启用。"}

    async def look_at_source(self, memory_id: str, question: str) -> dict[str, Any]:
        return {"status": "not_found", "message": "长期记忆未启用。"}

    async def user_message_committed(self, **_context: object) -> None:
        return None

    async def interaction_finalized(self, **_context: object) -> None:
        return None

    def task_completed(self, result: TaskMemoryResult) -> None:
        return None

    async def checkpoint_created(
        self, _checkpoint: ContextCheckpoint, _segment: RuntimeContextSegment
    ) -> None:
        return None

    async def remember(self, *_args: object, **_kwargs: object) -> BackendRecord:
        raise MemoryUnavailable("长期记忆未启用")

    async def curate_memory(
        self, instruction: object, *, session_id: str = "", interaction_id: str = "",
        source_event_id: str = "",
    ) -> dict[str, object]:
        return unavailable_curation()

    async def recall(self, *_args: object, **_kwargs: object) -> MemoryRecall:
        raise MemoryUnavailable("长期记忆未启用")

    async def prepare_context(
        self, *_args: object, **_kwargs: object
    ) -> DisabledRetrievalContext:
        return {"profile": [], "profile_version": 0, "evidence": [],
                "narrative": [], "trace": {"degraded": True}}

    async def context_packet(self, *_args: object, **_kwargs: object) -> str:
        return ""

    async def evidence(self, *_args: object, **_kwargs: object) -> list[dict[str, object]]:
        return []

    async def evidence_with_trace(
        self, query: str, *, session_id: str = "", top_k: int = 5
    ) -> EvidenceWithTrace:
        return {"items": [], "retrieval": {
            "query": query, "session_id": session_id, "consumer": "codex",
            "mode": "direct", "top_k": top_k, "elapsed_ms": 0,
            "profile": [], "profile_version": 0, "evidence": [], "narrative": [],
            "trace": {"degraded": True, "reason": "disabled"}}}

    async def stable_profile(self, **_kwargs: object) -> str:
        return ""

    def last_activation(self) -> MemoryActivation | None:
        return None

    async def snapshot(self, **_kwargs: object) -> BackendRecord:
        return {
            "nodes": [], "edges": [], "selected_id": None,
            "claims": [], "cards": [], "curations": [], "admissions": [],
            "profile": {"version": 0, "fields": []},
            "truncated": False,
            "statistics": {"node_count": 0, "edge_count": 0,
                           "matched_count": 0, "node_types": {},
                           "link_types": {}, "claim_count": 0,
                           "active_claim_count": 0, "card_count": 0, "curation_count": 0,
                           "admission_count": 0},
        }

    async def list_memories(self) -> list[BackendRecord]:
        return []

    async def delete_node(self, _memory_id: str) -> BackendRecord:
        raise MemoryUnavailable("长期记忆未启用")

    async def forget(self, _memory_ids: list[str]) -> BackendRecord:
        raise MemoryUnavailable("长期记忆未启用")

    async def health(self) -> BackendRecord:
        return {"status": "disabled"}

    async def await_idle(self) -> None:
        return None

    async def close(self) -> None:
        return None
