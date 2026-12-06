"""Compose the production Memory capability behind one application boundary."""

import os
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from boxagent.application.memory import DisabledMemoryModule, MemoryModule
from boxagent.application.memory_admission import AdmissionListener, JsonAdmissionHistoryStore
from boxagent.application.memory_consolidation import MemoryConsolidationCoordinator
from boxagent.application.memory_context import MemoryContextProvider
from boxagent.application.memory_curator import (
    CurationListener,
    DeepSeekMemoryCurationPlanner,
    JsonCurationHistoryStore,
    MemoryCurator,
)
from boxagent.application.memory_ingestion import MemoryIngestionCoordinator
from boxagent.application.memory_migration import LegacyCanonicalMemoryImporter
from boxagent.application.memory_narrative import NarrativeProjector
from boxagent.application.memory_profile import (
    DeepSeekProfileConstructor,
    JsonProfileStore,
    ProfileProjector,
)
from boxagent.application.visual_memory import VisualMemoryCoordinator
from boxagent.bootstrap.settings import Settings
from boxagent.core.ids import new_event_id
from boxagent.domain.conversation.contracts import SessionStore
from boxagent.domain.conversation.models import ProductEvent
from boxagent.domain.memory.activation import ActivationListener
from boxagent.domain.memory.consolidation import SessionTurn
from boxagent.domain.memory.contracts import MemoryBackend, MemoryLog
from boxagent.domain.memory.policy import contains_secret
from boxagent.domain.memory.service import MemoryService
from boxagent.domain.memory.visual import VisualEpisodeBackend, VisualEvidence, VisualMemorySource
from boxagent.infrastructure.context.intent import IntentReference
from boxagent.infrastructure.context.task_continuation import TaskContinuationReviewer
from boxagent.infrastructure.memory import JevMemWorker
from boxagent.infrastructure.memory.embedding_model import EMBEDDING_MARKER
from boxagent.infrastructure.memory.jev_mem.deepseek_transport import DeepSeekSessionTransport
from boxagent.infrastructure.memory.jev_mem.extraction_payloads import SESSION_PROMPT_VERSION
from boxagent.infrastructure.memory.jev_mem.local_extractor import DeepSeekSessionExtractor
from boxagent.infrastructure.memory.visual_extractor import GroundedVisualEpisodeExtractor
from boxagent.infrastructure.persistence import JsonMemoryJobStore
from boxagent.infrastructure.persistence.json_consolidation_state import JsonConsolidationStateStore
from boxagent.infrastructure.persistence.visual_evidence import LocalVisualEvidenceStore
from boxagent.infrastructure.runtimes.codex.session import CodexRuntimeHost


def _dialogue_line(event: ProductEvent) -> str:
    if (event.type == "message.final" and event.role in {"user", "assistant"}
            and event.content and not contains_secret(event.content)):
        return f"{event.role}: {event.content[:240]}"
    return ""


def _same_turn_reply(events: list[ProductEvent], cutoff: int) -> str:
    source = events[cutoff]
    if source.type != "message.final" or source.role != "user":
        return ""
    for index in range(cutoff + 1, len(events)):
        event = events[index]
        if event.type != "message.final":
            continue
        if source.interaction_id:
            if event.interaction_id != source.interaction_id:
                continue
        elif event.role == "user":
            break
        if event.role == "assistant" and event.content and not contains_secret(event.content):
            return event.content[:240]
    return ""


def create_intent_reference(app_settings: Settings) -> IntentReference:
    worker = JevMemWorker(
        python=app_settings.jev_mem_python,
        workspace=app_settings.root,
        command=[
            str(app_settings.jev_mem_python),
            "-m", "boxagent.infrastructure.memory.intent_worker",
        ],
        decision_api_key=app_settings.decision_api_key,
        decision_base_url=app_settings.decision_base_url,
        decision_model=app_settings.decision_model,
        log_path=app_settings.log_dir / "intent-worker.log")
    reviewer = TaskContinuationReviewer(
        api_key=app_settings.deepseek_api_key, base_url=app_settings.deepseek_base_url,
        model=app_settings.deepseek_model) if app_settings.deepseek_api_key else None
    return IntentReference(worker, pending_reviewer=reviewer)


def create_memory_module(
    *, app_settings: Settings, conversation_store: SessionStore, runtime_host: CodexRuntimeHost,
    model: str, provider: str, log: MemoryLog, backend_override: MemoryBackend | None = None,
    on_activation: ActivationListener | None = None,
    on_curation: CurationListener | None = None,
    on_admission: AdmissionListener | None = None,
) -> MemoryModule:
    del runtime_host, model, provider
    # This store carries durable ingestion jobs only. Jev-Mem owns all memory
    # nodes, relations, indexes and snapshots.
    job_store = JsonMemoryJobStore(app_settings.data_dir / "memory")
    admission_store = JsonAdmissionHistoryStore(
        app_settings.data_dir / "memory/admission_history.json",
    )
    consolidate_sessions = (
        app_settings.memory_session_consolidation_enabled
        and os.environ.get("BOXAGENT_JEV_USE_CLAIMS_CARDS", "1").strip().lower()
        not in {"0", "false"}
    )
    model_dir = os.environ.get("BOXAGENT_EMBEDDING_MODEL")
    installed_encoder = model_dir and (Path(model_dir) / EMBEDDING_MARKER).is_file()
    backend = backend_override if backend_override is not None else JevMemWorker(
        python=app_settings.jev_mem_python,
        cache_dir=app_settings.jev_mem_cache,
        backend=app_settings.jev_mem_backend,
        workspace=app_settings.root,
        decision_api_key=app_settings.decision_api_key,
        decision_base_url=app_settings.decision_base_url,
        decision_model=app_settings.decision_model,
        log_path=app_settings.log_dir / "memory/worker.log",
        durable_remember=consolidate_sessions,
        # Cold start can rebuild a legacy graph before replying to the prewarm.
        startup_timeout=900 if installed_encoder else 90,
    )
    profile_store = JsonProfileStore(
        app_settings.data_dir / "memory/projections/profile.json")

    async def profile_context(
        session_id: str, source_event_id: str, *, observation: str = "",
    ) -> list[str]:
        events = await conversation_store.read_events(session_id)
        cutoff = next(
            (i for i, event in enumerate(events)
             if source_event_id and event.event_id == source_event_id),
            None,
        )
        messages = [
            line
            for event in events[:cutoff]
            if (cutoff is not None or event.content != observation)
            and (line := _dialogue_line(event))
        ]
        if cutoff is not None and (reply := _same_turn_reply(events, cutoff)):
            return [*messages[-5:], f"assistant: {reply}"]
        return messages[-6:]

    async def curation_context(session_id: str) -> list[str]:
        events = await conversation_store.read_events(session_id)
        return [line for event in events if (line := _dialogue_line(event))][-8:]

    async def assistant_reply_context(
        session_id: str, turns: Sequence[SessionTurn],
    ) -> dict[str, str]:
        events = await conversation_store.read_events(session_id)
        positions = {event.event_id: index for index, event in enumerate(events)
                     if event.type == "message.final" and event.role == "user"}
        replies: dict[str, str] = {}
        for turn in turns:
            for source in turn.source_event_ids:
                if source in positions and (reply := _same_turn_reply(events, positions[source])):
                    replies[turn.source_id] = reply
                    break
        return replies

    profile_projector = ProfileProjector(
        profile_store,
        DeepSeekProfileConstructor(
            api_key=app_settings.deepseek_api_key,
            base_url=app_settings.deepseek_base_url,
            model=app_settings.deepseek_model,
        ),
        context_loader=profile_context,
    )
    context = MemoryContextProvider(backend, profile_store)
    service = MemoryService(
        backend, job_store,
        projection_callback=context.refresh_stable_profile,
        profile_projector=profile_projector,
        on_activation=on_activation,
    )
    consolidation = None
    if consolidate_sessions and isinstance(backend, JevMemWorker):
        transport = DeepSeekSessionTransport(
            api_key=app_settings.deepseek_api_key, base_url=app_settings.deepseek_base_url,
        ) if app_settings.deepseek_api_key else None
        extractor = DeepSeekSessionExtractor(
            transport, model=app_settings.deepseek_model,
        ) if transport is not None else None
        consolidation = MemoryConsolidationCoordinator(
            backend, job_store,
            JsonConsolidationStateStore(app_settings.data_dir / "memory/consolidation_state.json"),
            extractor=extractor, extractor_model=app_settings.deepseek_model,
            prompt_version=SESSION_PROMPT_VERSION,
            idle_seconds=app_settings.memory_consolidation_idle_seconds,
            min_turns=app_settings.memory_consolidation_min_turns,
            log=log, stop_extractor=transport.close if transport is not None else None,
            assistant_reply_loader=assistant_reply_context,
        )
    curator = MemoryCurator(
        service,
        DeepSeekMemoryCurationPlanner(
            api_key=app_settings.deepseek_api_key, base_url=app_settings.deepseek_base_url,
            model=app_settings.deepseek_model,
        ) if app_settings.deepseek_api_key else None,
        profile_store=profile_store, context_loader=curation_context,
        on_deleted=consolidation.notify_deleted_sources if consolidation is not None else None,
        on_remembered=consolidation.notify_session_activity if consolidation is not None else None,
        refresh_projection=context.refresh_stable_profile, log=log,
        history_store=JsonCurationHistoryStore(
            app_settings.data_dir / "memory/curation_history.json",
        ),
        on_update=on_curation,
    )
    ingestion = MemoryIngestionCoordinator(
        conversation_store, job_store,
        log=log, service=service,
        on_admitted=consolidation.notify_session_activity if consolidation is not None else None,
        admission_store=admission_store, on_admission=on_admission,
    )
    narrative = NarrativeProjector(backend, log=log)
    migration = LegacyCanonicalMemoryImporter(
        backend,
        app_settings.data_dir / "memory/ledger/snapshot.json",
        app_settings.data_dir / "memory/migrations/canonical-ledger-v1.json",
        profile_projector=profile_projector,
        log=log,
    )
    return MemoryModule(
        service, context, ingestion, narrative, migration, trace=log, consolidation=consolidation,
        curator=curator, admission_store=admission_store,
    )


def configure_visual_memory(
    memory: MemoryModule | DisabledMemoryModule,
    source: VisualMemorySource,
    *,
    app_settings: Settings,
    conversation_store: SessionStore,
) -> None:
    if isinstance(memory, DisabledMemoryModule):
        return

    async def completed(evidence: VisualEvidence, result: dict[str, Any]) -> None:
        await conversation_store.append_event(ProductEvent(
            sequence=0, event_id=new_event_id(), type="memory.visual.completed",
            session_id=evidence.session_id, interaction_id=evidence.interaction_id,
            occurred_at=time.time(), source="visual_memory",
            data={"evidence_id": evidence.evidence_id, **result}))

    backend = memory._service.backend
    if isinstance(backend, VisualEpisodeBackend):
        memory.configure_visual(VisualMemoryCoordinator(
            backend, LocalVisualEvidenceStore(app_settings.data_dir / "memory/media"),
            GroundedVisualEpisodeExtractor(api_key=app_settings.deepseek_api_key,
                                           base_url=app_settings.deepseek_base_url,
                                           model=app_settings.deepseek_model),
            source, completed=completed))
