"""Application lifecycle owner and feature composition boundary."""

import asyncio
import json
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict
from typing import Any, Literal, Protocol
from uuid import uuid4

from boxagent.agent.harness.wechat_tools import WeChatToolGateway
from boxagent.application.camera import CameraInteractionService
from boxagent.application.event_runs import ExternalEventIntegration
from boxagent.application.game_news import GameNewsMonitor
from boxagent.application.lol_companion import LolCompanion
from boxagent.application.memory import DisabledMemoryModule, MemoryModule
from boxagent.application.skill_authoring import (
    SkillAuthoringService,
    has_explicit_skill_authorization,
    is_pending_skill_confirmation,
)
from boxagent.application.web_research import WebResearchService
from boxagent.application.wechat.diagnostics import WeChatDiagnostics
from boxagent.core.events import StateEvents
from boxagent.core.ids import new_event_id
from boxagent.core.states import Executor, Snapshot, Voice
from boxagent.domain.context import project_context
from boxagent.domain.context.contracts import ContextObserver
from boxagent.domain.context.models import LedgerEvent, reference_fields
from boxagent.domain.conversation.models import InteractionContext, ProductEvent
from boxagent.domain.conversation.service import ConversationService
from boxagent.domain.events.models import EventBatch, EventDecision
from boxagent.domain.execution.service import ExecutionService, ExecutorFactory
from boxagent.domain.interaction.delegation import delegation_exclusion
from boxagent.domain.interaction.service import (
    InteractionService,
    VoiceFactory,
    _HistoryBuilder,
    _TurnPreparation,
)
from boxagent.domain.memory.contracts import BackendRecord, MemoryUnavailable
from boxagent.domain.memory.evidence import ordered_recall_sources
from boxagent.domain.memory.models import TaskMemoryResult
from boxagent.domain.memory.policy import require_memory_ids
from boxagent.domain.memory.service import MemoryRecall
from boxagent.domain.memory.visual import requests_visual_memory
from boxagent.domain.notification import NotificationOutbox
from boxagent.domain.notification.models import NotificationItem
from boxagent.domain.perception.service import PerceptionObserver, PerceptionService
from boxagent.domain.proactivity.game_news import Game, GameNews
from boxagent.domain.proactivity.lol_culture import LolCultureService
from boxagent.domain.proactivity.lol_knowledge import LolKnowledge, LolKnowledgeKind
from boxagent.domain.skill import SkillDraftStatus
from boxagent.domain.skill.service import SkillService
from boxagent.domain.web.contracts import WebResearchView
from boxagent.domain.web.game_context import game_reference_question, preferred_game_sites

logger = logging.getLogger(__name__)


class RuntimeResource(Protocol):
    async def start(self) -> None: ...

    async def close(self) -> None: ...


class TaskTraceReader(Protocol):
    def read(self, task_id: str) -> dict[str, object]: ...


class ContextHistoryReader(Protocol):
    def read(self, session_id: str) -> list[LedgerEvent]: ...


class BoxAgentApplication:
    """Own feature services and expose commands consumed by the native host."""

    def __init__(
        self,
        publish: Callable[[dict[str, object]], None],
        executor_factory: ExecutorFactory,
        voice_factory: VoiceFactory | None,
        *,
        memory: MemoryModule | DisabledMemoryModule | None = None,
        conversation_service: ConversationService | None = None,
        runtime_resources: Iterable[RuntimeResource] = (),
        voice_history_builder: _HistoryBuilder | None = None,
        skill_service: SkillService | None = None,
        skill_authoring: SkillAuthoringService | None = None,
        task_trace_reader: TaskTraceReader | None = None,
        notification_outbox: NotificationOutbox | None = None,
        context_ledger: ContextHistoryReader | None = None,
        context_observer: ContextObserver | None = None,
        context_history: ContextHistoryReader | None = None,
        turn_preparer: _TurnPreparation | None = None,
        web_research: WebResearchService | None = None,
        lol_knowledge: LolKnowledge | None = None,
        lol_culture: LolCultureService | None = None,
    ) -> None:
        self.events = StateEvents(publish)
        self.camera: CameraInteractionService | None = None
        self.conversation_service = conversation_service or ConversationService()
        self.notification_outbox = notification_outbox or NotificationOutbox()
        self.execution_service = ExecutionService(
            self.events, executor_factory, conversation=self.conversation_service,
            on_terminal=self._task_terminal)
        self.memory = memory or DisabledMemoryModule()
        self.web_research = web_research or WebResearchService(None)
        self.lol_knowledge = lol_knowledge
        self.lol_culture = lol_culture
        self.skill_service = skill_service
        self.skill_authoring = skill_authoring
        self.task_trace_reader = task_trace_reader
        self.context_ledger = context_ledger
        self.context_observer = context_observer
        self.context_history = context_history
        self.context_cache: dict[str, tuple[tuple[int, int, float], dict[str, object]]] = {}
        self.perception_service = PerceptionService(self.events)
        self.interaction_service = InteractionService(
            self.events, voice_factory, self.handle_tool,
            conversation=self.conversation_service,
            history_builder=voice_history_builder,
            notification_event=self._voice_notification_event,
            memory=self.memory,
            turn_preparer=turn_preparer,
            context_observer=context_observer)
        self.interaction_service.task_reference = self.execution_service.clarification_reference
        self.runtime_resources = tuple(runtime_resources)
        self.skill_jobs: set[asyncio.Task[None]] = set()
        self.game_news: GameNewsMonitor | None = None
        self.lol_companion: LolCompanion | None = None
        self._companion_session_lock = asyncio.Lock()
        self._started = False
        self._closed = False
        self.external_events: ExternalEventIntegration | None = None
        self.wechat_tools: WeChatToolGateway | None = None
        self.wechat_diagnostics: WeChatDiagnostics | None = None
        self._notification_history_lock = asyncio.Lock()

    async def start(self) -> None:
        if self._started:
            return
        session = await self.conversation_service.start()
        await self.notification_outbox.start()
        if self.notification_outbox.repository is not None:
            for item in self.notification_outbox.repository.list():
                if item.kind == "external_event" and item.status == "delivered":
                    await self.conversation_service.append_notification(item)
        if self.skill_authoring is not None:
            self.skill_authoring.recover_interrupted()
        if session:
            self.events.emit("session.ready", session_id=session.session_id,
                             session_title=session.title)
        for resource in self.runtime_resources:
            await resource.start()
        await self.memory.start()
        if self.game_news is not None:
            await self.game_news.start()
        if self.external_events is not None:
            await self.external_events.start()
        self._started = True
        await self.deliver_pending_notifications()

    async def announce_game_news(self, game: Game, news: GameNews | None) -> None:
        if not self.state.game_companion_enabled:
            return
        if news is None:
            headline = f"《{game.name}》打开了，暂时没有查到近期动态。"
        elif news.community_topic:
            headline = f"《{game.name}》的 Steam 社区讨论：{news.title}"
        else:
            headline = f"《{game.name}》打开了。{news.source}：{news.title}"
        self.events.emit("game.news", game_news_text=headline,
                         game_news_url=news.url if news else "")
        try:
            await self.interaction_service.announce_game_news(
                headline, community_topic=bool(news and news.community_topic))
        except Exception:
            logger.warning("Game news voice announcement failed", exc_info=True)

    @property
    def state(self) -> Snapshot:
        return self.events.state

    @property
    def job(self) -> asyncio.Task[dict[str, object]] | None:
        return self.execution_service.job

    @property
    def executor(self) -> Executor | None:
        return self.execution_service.executor

    @property
    def last_result(self) -> dict[str, object]:
        return self.execution_service.last_result

    @property
    def voice(self) -> Voice | None:
        return self.interaction_service.voice

    @property
    def voice_task(self) -> asyncio.Task[None] | None:
        return self.interaction_service.task

    @property
    def observer(self) -> PerceptionObserver | None:
        return self.perception_service.observer

    @observer.setter
    def observer(self, value: PerceptionObserver | None) -> None:
        self.perception_service.observer = value

    def emit(self, kind: str, /, **changes: object) -> None:
        self.events.emit(kind, **changes)

    async def toggle_context(self) -> None:
        await self.perception_service.toggle()

    def set_game_companion_mode(self, enabled: bool) -> dict[str, object]:
        if type(enabled) is not bool:
            raise ValueError("陪玩模式开关必须为布尔值")
        if enabled and not self.state.game_companion_available:
            raise ValueError("当前运行环境尚未启用陪玩功能")
        self.events.emit("game.companion_mode_changed", game_companion_enabled=enabled)
        self.interaction_service.set_companion_mode(enabled)
        return {"status": "succeeded", "enabled": enabled}

    async def toggle_lol_companion(self) -> dict[str, object]:
        if self.lol_companion is None:
            raise ValueError("当前 Engine 未装配 LOL 陪玩")
        await self.lol_companion.toggle()
        self.events.emit("context.scope_changed", context_text="", context_at=0,
                         context_app="", context_window_id=0)
        return {"enabled": self.lol_companion.enabled}

    async def set_companion_session(
        self, game: Literal["lol", "wuwa"], enabled: bool
    ) -> dict[str, object]:
        """Apply a user-requested companion mode and ensure voice is ready when enabling it."""
        async with self._companion_session_lock:
            lol = self.lol_companion
            if game == "lol" and lol is None:
                raise ValueError("当前 Engine 未装配 LOL 陪玩")
            if game == "wuwa" and enabled and not self.state.game_companion_available:
                raise ValueError("当前运行环境尚未启用陪玩功能")
            if enabled:
                # The first poll can generate an in-match greeting immediately.
                await self.interaction_service.ensure_microphone()
            if game == "lol":
                assert lol is not None
                if enabled and self.state.game_companion_enabled:
                    self.set_game_companion_mode(False)
                await lol.set_enabled(enabled)
                self.events.emit("context.scope_changed", context_text="", context_at=0,
                                 context_app="", context_window_id=0)
            else:
                self.set_game_companion_mode(enabled)
                if enabled and lol is not None and lol.enabled:
                    await lol.set_enabled(False)
                    self.events.emit("context.scope_changed", context_text="", context_at=0,
                                     context_app="", context_window_id=0)
            if not self.state.lol_companion_enabled and not self.state.game_companion_enabled:
                await self.interaction_service.set_companion_speech_muted(False)
                if not self.interaction_service.connection_microphone:
                    await self.interaction_service.release_companion_microphone(keep_playback=False)
            return {"status": "succeeded", "game": game, "enabled": enabled}

    async def set_companion_audio(
        self, control: Literal["microphone", "speech"], enabled: bool
    ) -> None:
        async with self._companion_session_lock:
            if not (self.state.lol_companion_enabled or self.state.game_companion_enabled):
                raise ValueError("请先开启陪玩")
            interaction = self.interaction_service
            if control == "speech":
                await interaction.set_companion_speech_muted(not enabled)
            elif enabled:
                await interaction.ensure_microphone()
            else:
                await interaction.release_companion_microphone(keep_playback=True)

    async def toggle_voice(self) -> None:
        await self.interaction_service.toggle()
        await self.deliver_pending_notifications()

    async def wake_voice(self, greeting: str) -> None:
        await self.interaction_service.wake(greeting)

    async def start_task(self, goal: object, *, from_text: bool = False) -> dict[str, object]:
        return await self.execution_service.start(goal, from_text=from_text)

    async def submit_text(self, goal: object) -> dict[str, object]:
        if self.interaction_service.voice_factory is None:
            return await self.execution_service.submit_text(goal)
        confirmation = await self._pending_skill_confirmation(goal)
        if confirmation is not None:
            return confirmation
        result = await self.interaction_service.submit_text(goal)
        await self.deliver_pending_notifications()
        return result

    async def _pending_skill_confirmation(self, goal: object) -> dict[str, object] | None:
        if (self.skill_authoring is None
                or not isinstance(goal, str)
                or not is_pending_skill_confirmation(goal)):
            return None
        session = await self.conversation_service.active_session()
        if session is None:
            return None
        draft = self.skill_authoring.latest(
            session_id=session.session_id,
            statuses=(SkillDraftStatus.PENDING, SkillDraftStatus.PREPARING))
        if draft is None:
            return None

        async def install(interaction: InteractionContext) -> str:
            if draft.status == SkillDraftStatus.PREPARING:
                return "Skill 草稿还在后台生成，完成后我会主动提醒你。"
            result = await self.install_skill_draft("", interaction=interaction)
            return str(result.get("message", "Skill 已安装。"))

        return await self.interaction_service.submit_host_text(goal, install)

    async def list_notifications(self, *, pending_only: bool = True) -> list[dict[str, object]]:
        if pending_only:
            items = await self.notification_outbox.pending()
        elif self.notification_outbox.repository:
            items = self.notification_outbox.repository.list()
        else:
            items = []
        return [item.payload() for item in items]

    async def acknowledge_notification(
        self, notification_id: str, channel: str, receipt: str = "presented"
    ) -> dict[str, object]:
        async with self._notification_history_lock:
            item = await self.notification_outbox.acknowledge(
                notification_id, channel, receipt)
            if item.kind == "external_event":
                await self.conversation_service.append_notification(item)
        changes = {}
        if self.state.notification_id == notification_id:
            changes = {"notification_unread": False}
        self.events.emit("notification.delivered", **changes)
        if item.kind == "external_event":
            self.events.emit("conversation.updated")
        return item.payload()

    async def publish_event_notification(self, batch: EventBatch, decision: EventDecision) -> None:
        selected = set(decision.source_event_ids)
        refs = tuple(
            {
                "source": event.source,
                "account_id": event.account_id,
                "subject_id": event.subject_id,
                "sender_id": event.sender_id,
                "event_id": event.event_id,
            }
            for event in batch.events
            if event.event_id in selected
        )
        item = await self.notification_outbox.enqueue_event(
            run_id=batch.run_id, session_id=batch.session_id, summary=decision.summary,
            source_event_ids=decision.source_event_ids, source_refs=refs)
        if item.status in {"delivered", "delivering"}:
            return
        wechat = [
            event
            for event in batch.events
            if event.source == "wechat" and event.event_id in selected
        ]
        single = wechat[0] if len(wechat) == 1 else None
        self.events.emit("notification.pending", notification_id=item.notification_id,
                         notification_text=item.summary, notification_unread=True,
                         notification_source="wechat" if wechat else "",
                         notification_sender=single.sender_name if single else "",
                         notification_body=single.content if single else "")
        if not await self._deliver_voice_notification(item):
            self._publish_system_notification(item)

    async def deliver_pending_notifications(self) -> None:
        for item in await self.notification_outbox.pending():
            if item.status == "delivering":
                continue
            if await self._deliver_voice_notification(item):
                continue
            self._publish_system_notification(item)

    async def list_sessions(self, *, include_archived: bool = False) -> list[dict[str, object]]:
        sessions = await self.conversation_service.list_sessions(
            include_archived=include_archived)
        return [item.payload() for item in sessions]

    async def create_session(self, title: str = "新会话") -> dict[str, object]:
        self._require_idle_session_switch()
        await self.interaction_service.reset_session()
        session = await self.conversation_service.create_session(title)
        self.events.emit("session.created", **self._session_state(
            session.session_id, session.title))
        return session.payload()

    async def activate_session(self, session_id: str) -> dict[str, object]:
        self._require_idle_session_switch()
        await self.interaction_service.reset_session()
        session = await self.conversation_service.activate_session(session_id)
        messages = await self.conversation_service.recent_messages(session.session_id)
        user_text = next((item.content for item in reversed(messages)
                          if item.role == "user"), "")
        assistant_text = next((item.content for item in reversed(messages)
                               if item.role == "assistant"), "")
        self.events.emit("session.activated", **self._session_state(
            session.session_id, session.title,
            user_text=user_text, assistant_text=assistant_text))
        return session.payload()

    async def archive_session(self, session_id: str) -> dict[str, object]:
        self._require_idle_session_switch()
        await self.interaction_service.reset_session()
        archived = await self.conversation_service.archive_session(session_id)
        active = await self.conversation_service.active_session()
        if active is None:
            active = await self.conversation_service.create_session()
        messages = await self.conversation_service.recent_messages(active.session_id)
        user_text = next((item.content for item in reversed(messages)
                          if item.role == "user"), "")
        assistant_text = next((item.content for item in reversed(messages)
                               if item.role == "assistant"), "")
        self.events.emit("session.archived", **self._session_state(
            active.session_id, active.title,
            user_text=user_text, assistant_text=assistant_text))
        return archived.payload()

    async def session_events(
        self, session_id: str, *, after_sequence: int = 0, limit: int | None = None
    ) -> list[dict[str, object]]:
        events = await self.conversation_service.events(
            session_id, after_sequence=after_sequence, limit=limit)
        return [item.payload() for item in events]

    async def session_timeline(self, session_id: str, *, after_seq: int = 0,
                               limit: int = 150) -> list[dict[str, object]]:
        stream = getattr(self.conversation_service.store, "events", None)
        if stream is None:
            return await self.session_events(session_id, after_sequence=after_seq, limit=limit)
        rows = await asyncio.to_thread(stream.read, session_id, after_seq=after_seq)
        return [row.payload() for row in rows[-max(1, min(limit, 500)):]]

    def _require_idle_session_switch(self) -> None:
        if self.execution_service.job and not self.execution_service.job.done():
            raise RuntimeError("任务执行期间不能切换 Session；请等待完成或先停止任务")

    @staticmethod
    def _session_state(
        session_id: str,
        session_title: str,
        *,
        user_text: str | None = "",
        assistant_text: str | None = "",
    ) -> dict[str, object]:
        """Replace every Session-owned projection when the active Session changes."""
        return {
            "session_id": session_id,
            "session_title": session_title,
            "task": "idle",
            "task_id": "",
            "task_started_at": 0,
            "task_ended_at": 0,
            "task_activity_at": 0,
            "task_text": "",
            "user_text": user_text,
            "assistant_text": assistant_text,
            "web_research": None,
            "approval": "",
            "error": "",
            "notification_id": "",
            "notification_text": "",
            "notification_unread": False,
        }

    async def run_job(self, goal: str) -> dict[str, object]:
        return await self.execution_service._run(goal)

    def progress(self, text: str) -> None:
        self.execution_service.progress(text)

    async def approve(self, params: dict[str, object]) -> bool:
        return await self.execution_service.approve(params)

    async def answer_approval(self, allowed: bool) -> None:
        await self.execution_service.answer_approval(allowed)

    async def cancel_task(self) -> dict[str, object]:
        return await self.execution_service.cancel()

    async def cancel_all_tasks(self) -> dict[str, object]:
        return await self.execution_service.cancel_all()

    async def stop_voice(self) -> None:
        await self.interaction_service.stop()

    async def remember_memory(self, content: object, *, source: str = "explicit") -> BackendRecord:
        return await self.memory.remember(content, source=source)

    async def recall_memory(self, query: object, *, top_k: int | None = None) -> dict[str, object]:
        return dict(await self.memory.recall(query, top_k=top_k))

    async def memory_evidence(self, memory_id: str) -> dict[str, Any]:
        return await self.memory.visual_evidence(memory_id)

    def memory_activation(self) -> dict[str, Any] | None:
        activation = self.memory.last_activation()
        return dict(activation) if activation is not None else None

    async def _context_events(self, session_id: str) -> tuple[list[LedgerEvent], str]:
        """Prefer the live ledger; fall back to trace reconstruction for old Sessions."""
        events = (await asyncio.to_thread(self.context_ledger.read, session_id)
                  if self.context_ledger is not None else [])
        if events or self.context_history is None:
            return events, "ledger"
        return (await asyncio.to_thread(self.context_history.read, session_id),
                "trace_replay")

    async def context_snapshot(self, session_id: str = "") -> dict[str, object]:
        """Project the Session Context Ledger for the admin Context viewer."""
        if not session_id:
            active = await self.conversation_service.active_session()
            session_id = active.session_id if active else ""
        if not session_id:
            return {"status": "empty", "session_id": "",
                    "message": "当前没有活动 Session"}
        if self.context_ledger is None:
            return {"status": "unavailable", "session_id": session_id,
                    "message": "Context Ledger 未启用"}
        try:
            events, source = await self._context_events(session_id)
        except ValueError as exc:
            return {"status": "corrupt", "session_id": session_id,
                    "message": str(exc)}
        title = ""
        for item in await self.conversation_service.list_sessions(include_archived=True):
            if item.session_id == session_id:
                title = item.title
        if not events:
            return {"status": "empty", "session_id": session_id,
                    "session_title": title,
                    "message": f"「{title or session_id}」还没有发给 Qwen 的上下文；"
                               "开启语音或发一句文字后点刷新"}
        key = (len(events), events[-1].seq, events[-1].time)
        cached = self.context_cache.get(session_id)
        if cached is None or cached[0] != key:
            cached = (key, project_context(session_id, events))
            self.context_cache[session_id] = cached
        return {"status": "ready", "session_title": title, "source": source, **cached[1]}

    async def context_entry(
        self, session_id: str, seq: int, *, part: str = "",
    ) -> dict[str, object]:
        """Return the full model-visible text of one ledger entry."""
        if self.context_ledger is None or not session_id:
            return {"status": "unavailable", "content": ""}
        events, _source = await self._context_events(session_id)
        for event in events:
            if event.seq != int(seq):
                continue
            content = str(event.data.get("content") or "")
            if part:
                if event.type != "system/message" or event.data.get("category") not in {
                    "reference", "system_other",
                }:
                    break
                value = reference_fields(content).get(part)
                if value is None:
                    break
                content = value if isinstance(value, str) else json.dumps(
                    value, ensure_ascii=False, indent=2,
                )
            return {"status": "ready", "seq": event.seq, "content": content}
        return {"status": "missing", "content": ""}

    async def memory_snapshot(
        self, *, query: str = "", selected_id: str | None = None, node_limit: int = 100,
        edge_limit: int = 200, statuses: object = None,
    ) -> BackendRecord:
        return await self.memory.snapshot(
            query=query, selected_id=selected_id, node_limit=node_limit, edge_limit=edge_limit,
            statuses=statuses,
        )

    async def delete_memory_node(self, memory_id: str) -> BackendRecord:
        return await self.memory.delete_node(memory_id)

    async def list_skills(self) -> list[dict[str, object]]:
        if self.skill_service is None:
            return []
        return [item.payload() for item in self.skill_service.list()]

    async def create_skill(self, **params: str) -> dict[str, object]:
        service = self._require_skill_service()
        item = service.create(
            params.get("skill_id", ""), name=params.get("name", ""),
            description=params.get("description", ""),
            instructions=params.get("instructions", ""))
        await self._sync_runtime_skills()
        return item.payload()

    async def update_skill(self, **params: str) -> dict[str, object]:
        service = self._require_skill_service()
        item = service.update(
            params.get("skill_id", ""), name=params.get("name", ""),
            description=params.get("description", ""),
            instructions=params.get("instructions", ""))
        await self._sync_runtime_skills()
        return item.payload()

    async def set_skill_enabled(self, skill_id: str, enabled: bool) -> dict[str, object]:
        service = self._require_skill_service()
        item = service.set_enabled(skill_id, enabled)
        await self._sync_runtime_skills()
        return item.payload()

    async def delete_skill(self, skill_id: str) -> dict[str, str]:
        service = self._require_skill_service()
        service.delete(skill_id)
        await self._sync_runtime_skills()
        return {"status": "succeeded", "skill_id": skill_id}

    async def find_skills(self, query: str, *, limit: int = 8) -> dict[str, object]:
        service = self._require_skill_authoring()
        return {"status": "succeeded", "skills": service.find(query, limit=limit)}

    async def prepare_skill_draft(
        self, request: str, *, interaction: InteractionContext | None = None
    ) -> dict[str, object]:
        service = self._require_skill_authoring()
        if self.execution_service.job and not self.execution_service.job.done():
            return {"status": "busy", "message": "请等待当前任务结束后再沉淀 Skill。"}
        session_id = interaction.session.session_id if interaction else ""
        interaction_id = interaction.interaction_id if interaction else ""
        task_id = ""
        if session_id and self.conversation_service.store:
            task_id = await self.conversation_service.latest_task_id(
                session_id, exclude_interaction_id=interaction_id)
        if not task_id:
            task_id = str(self.execution_service.last_result.get("task_id") or "")
        task_context = (self.task_trace_reader.read(task_id)
                        if self.task_trace_reader and task_id else
                        dict(self.execution_service.last_result))
        draft = service.begin(
            request, session_id=session_id, interaction_id=interaction_id)
        job = asyncio.create_task(self._run_skill_draft_job(
            draft.draft_id, request=request, session_id=session_id,
            interaction_id=interaction_id, task_context=task_context))
        self.skill_jobs.add(job)
        job.add_done_callback(self.skill_jobs.discard)
        self.events.emit("skill.draft.preparing")
        return {
            "status": "accepted",
            "draft_id": draft.draft_id,
            "message": "Skill 草稿已在后台生成；完成后会主动提醒用户。",
        }

    async def _run_skill_draft_job(
        self, draft_id: str, *, request: str, session_id: str, interaction_id: str,
        task_context: dict[str, object],
    ) -> None:
        authoring = self.skill_authoring
        try:
            if authoring is None:
                raise RuntimeError("Skill 草稿服务未配置")
            result = await authoring.prepare(
                request, session_id=session_id,
                interaction_id=interaction_id, task_context=task_context,
                draft_id=draft_id)
            if result["status"] == "preview":
                name = result["draft"].get("name") or result["draft"].get("skill_id")
                summary = f"Skill 草稿“{name}”已生成，回复“安装”即可应用。"
                outcome = "draft_ready"
                self.events.emit("skill.draft.ready")
            else:
                summary = result.get("message", "现有 Skill 已能覆盖该操作。")
                outcome = "not_needed"
                self.events.emit("skill.draft.not_needed")
        except Exception as exc:
            if authoring is not None:
                authoring.fail(draft_id, str(exc))
            summary = f"Skill 草稿生成失败：{str(exc) or type(exc).__name__}"
            outcome = "failed"
            self.events.emit("skill.draft.failed")
        await self._publish_background_result(
            session_id=session_id, interaction_id=interaction_id,
            operation_id=draft_id, outcome=outcome, summary=summary)

    async def install_skill_draft(
        self, draft_id: str, *, interaction: InteractionContext | None = None
    ) -> dict[str, object]:
        service = self._require_skill_authoring()
        authorization = (interaction.user_event.content or "") if interaction else ""
        if not has_explicit_skill_authorization(authorization):
            return {
                "status": "confirmation_required",
                "message": "安装或更新 Skill 会写入本地配置，请先让用户明确确认。",
                "draft_id": draft_id,
            }
        result = service.install(
            draft_id,
            session_id=(interaction.session.session_id if interaction else ""))
        await self._sync_runtime_skills()
        return result

    def _require_skill_service(self) -> SkillService:
        if self.skill_service is None:
            raise RuntimeError("Skill 管理服务未启用")
        return self.skill_service

    def _require_skill_authoring(self) -> SkillAuthoringService:
        if self.skill_authoring is None:
            raise RuntimeError("Skill 自动创建服务未启用")
        return self.skill_authoring

    async def _sync_runtime_skills(self) -> None:
        for resource in self.runtime_resources:
            sync = getattr(resource, "sync_skills", None)
            if sync:
                await sync()

    async def forget_memory(self, memory_ids: object) -> BackendRecord:
        return await self.memory.forget(require_memory_ids(memory_ids))

    def request_avatar_action(self, action: object) -> dict[str, str]:
        """Publish a validated semantic request; playback remains a UI concern."""
        if not isinstance(action, str) or action not in {"dance", "happy", "laugh", "shy"}:
            return {"status": "failed", "message": "不支持的桌宠动作"}
        self.events.emit("avatar.action", avatar_action=action,
                         avatar_action_id=uuid4().hex)
        return {"status": "requested", "action": action,
                "message": "已请求桌宠播放；界面尚未确认播放完成。"}

    async def _publish_web_research(self, view: WebResearchView,
                                    interaction: InteractionContext | None) -> bool:
        def active() -> bool:
            return interaction is None or (
                self.interaction_service.interaction is interaction
                and interaction.interaction_id not in self.interaction_service.closed_interactions
                and self.state.session_id == interaction.session.session_id)

        if not active():
            return False
        view = {
            **view,
            "session_id": interaction.session.session_id if interaction else self.state.session_id,
        }
        store = self.conversation_service.store
        if interaction and store and view["stage"] in {"ready", "empty", "failed"}:
            await store.append_event(ProductEvent(
                sequence=0, event_id=new_event_id(), type="web.research.completed",
                session_id=interaction.session.session_id,
                interaction_id=interaction.interaction_id, source="web_tools",
                occurred_at=time.time(), data={"web_research": view}))
        if active():
            self.events.emit("web.research.updated", web_research=view)
            return True
        return False

    async def _lookup_lol_knowledge(
        self, data: object, interaction: InteractionContext | None
    ) -> dict[str, object]:
        if self.lol_knowledge is None:
            return {"status": "failed", "message": "当前无法查询 LoL 资料"}
        if not isinstance(data, dict):
            return {"status": "failed", "message": "请选择英雄或装备并提供名称"}
        kind = data.get("kind")
        name = data.get("name")
        categories: dict[str, LolKnowledgeKind] = {
            value: value
            for value in ("champion", "item", "rune", "summoner", "basic", "champion_detail")
        }
        if (
            not isinstance(kind, str)
            or kind not in categories
            or not isinstance(name, str)
            or not 1 <= len(name.strip()) <= 80
        ):
            return {
                "status": "failed",
                "message": "请选择英雄、装备、符文、召唤师技能或基础知识并提供名称",
            }
        category = categories[kind]
        try:
            entry = await self.lol_knowledge.lookup(category, name.strip())
        except (OSError, ValueError):
            return {
                "status": "failed",
                "message": "暂时无法读取 LoL 资料源，请稍后再试或使用已缓存的资料",
            }
        if entry is None:
            return {"status": "not_found", "message": "没有匹配的资料，请核对英雄或装备的正式名称"}
        title = f"{entry.name} · {entry.source_name} {entry.version}"
        await self._publish_web_research(
            {
                "session_id": "",
                "interaction_id": interaction.interaction_id if interaction else "",
                "stage": "ready",
                "query": f"查阅 {entry.name}",
                "requested_version": "",
                "message": f"资料版本 {entry.version}，请以实际对局版本为准。",
                "retrieved_at": "",
                "sources": [
                    {
                        "title": title,
                        "url": entry.source_url,
                        "published_at": None,
                        "site_name": entry.source_name,
                        "read_status": "read",
                    }
                ],
            },
            interaction,
        )
        return {
            "status": "succeeded",
            "name": entry.name,
            "details": entry.details,
            "catalog_version": entry.version,
            "locale": entry.locale,
            "source_url": entry.source_url,
            "source_name": entry.source_name,
            "speech_guidance": "只解释用户问的部分，以资料版本为准，不推断实际对局版本。"
            "基础教学条目是带来源的整理，不包含当前版本的完整数值；需要精确机制时查阅 Wiki。",
        }

    async def _lookup_lol_culture(
        self, data: object, interaction: InteractionContext | None
    ) -> dict[str, object]:
        if self.lol_culture is None:
            return {"status": "failed", "message": "赛事文化资料尚未配置"}
        if not isinstance(data, dict):
            return {"status": "failed", "message": "请提供想了解的选手、英雄或梗"}
        query = data.get("query")
        purpose = data.get("purpose", "explain")
        if (
            not isinstance(query, str)
            or not 1 <= len(query.strip()) <= 80
            or not isinstance(purpose, str)
            or purpose not in {"explain", "banter"}
        ):
            return {"status": "failed", "message": "查询须为 1–80 字，purpose 为 explain 或 banter"}
        mode: Literal["explain", "banter"] = "banter" if purpose == "banter" else "explain"
        result = await self.lol_culture.lookup(query.strip(), purpose=mode)
        if result.status == "not_found" and mode == "explain":
            research = await self.handle_tool(
                "search_web",
                {
                    "query": f"英雄联盟赛事 {query.strip()} 名场面 出处",
                    "count": 3,
                },
                interaction=interaction,
            )
            return {
                "status": "web_result",
                "research": research,
                "message": "经典库未收录，下面是临时检索结果；只有摘要或来源不相关时说明未核实。",
                "speech_guidance": "仅依据相关正文回答；本次结果不会自动加入经典库。",
            }
        if result.status != "found":
            return {
                "status": "suppressed",
                "reason": result.status,
                "speech_guidance": "继续自然聊天，这次不接梗，不向用户解释内部冷却或屏蔽规则。",
            }
        await self._publish_web_research(
            {
                "session_id": "",
                "interaction_id": interaction.interaction_id if interaction else "",
                "stage": "ready",
                "query": query,
                "requested_version": "",
                "retrieved_at": "",
                "message": "经典赛事资料；不代表当前对局状态。",
                "sources": [
                    {
                        "title": entry.source_title,
                        "url": entry.source_url,
                        "published_at": None,
                        "site_name": "赛事文化资料库",
                        "read_status": "read",
                    }
                    for entry in result.entries
                ],
            },
            interaction,
        )
        return {
            "status": "succeeded",
            "entries": [asdict(entry) for entry in result.entries],
            "speech_guidance": (
                "解释时只讲用户问的梗和真实出处。接梗时最多一句，"
                "结合 usage 与 avoid；"
            "未观察到用户实际操作，不声称用户刚复刻名场面。summary 是整理，不是选手原话。"
            "只复述条目明确记录的事实，不补写残血、击杀数、局数、连招或解说台词。"
            "视频时间点为空时不得补写秒数。"),
        }

    async def _set_lol_culture_preference(self, data: object) -> dict[str, object]:
        if self.lol_culture is None or not isinstance(data, dict):
            return {"status": "failed", "message": "赛事文化偏好暂不可用"}
        enabled, name = data.get("enabled"), data.get("name", "")
        if not isinstance(enabled, bool) or not isinstance(name, str) or len(name) > 80:
            return {"status": "failed", "message": "请提供启用状态和可选的梗名"}
        affected = await self.lol_culture.set_preference(enabled=enabled, name=name.strip())
        if affected is None:
            return {"status": "not_found", "message": "没有找到唯一的梗，请确认具体名称"}
        return {
            "status": "succeeded",
            "affected": affected,
            "enabled": enabled,
            "message": "已保存主动接梗偏好；明确询问出处仍可查询。",
        }

    async def handle_tool(
        self, name: str, arguments: object, *, interaction: InteractionContext | None = None
    ) -> dict[str, object]:
        try:
            data: object = json.loads(arguments) if isinstance(arguments, str) else arguments
            if name == "cancel_task":
                return await self.cancel_task()
            if name == "cancel_all_tasks":
                return await self.cancel_all_tasks()
            if name == "task_status":
                return {**self.execution_service.last_result, "progress": self.state.task_text,
                        "task_queue": self.state.task_queue}
            if name == "play_avatar_action":
                action = data.get("action") if isinstance(data, dict) else None
                return dict(self.request_avatar_action(action))
            if name == "lookup_lol_culture":
                return await self._lookup_lol_culture(data, interaction)
            if name == "set_lol_culture_preference":
                return await self._set_lol_culture_preference(data)
            if name == "lookup_lol_knowledge":
                return await self._lookup_lol_knowledge(data, interaction)
            if not isinstance(data, dict):
                message = "联网工具参数必须是对象" if name in {"search_web", "read_webpage"} else (
                    "请明确开启或关闭陪玩模式"
                    if name == "set_game_companion_mode" else "工具参数必须是对象"
                )
                return {"status": "failed", "message": message}
            if name in {"search_web", "read_webpage"}:
                scope = interaction.interaction_id if interaction else ""
                if name == "search_web":
                    query = data.get("query")
                    if interaction:
                        game, target = data.get("game_name", ""), data.get("target_name", "")
                        question = game_reference_question(
                            interaction.user_event.content or "",
                            game=game if isinstance(game, str) else "",
                            target=target if isinstance(target, str) else "",
                            known_text="\n".join(
                                event.content or ""
                                for event in interaction.prior_messages[-8:]
                                if event.role == "user"
                            ),
                            has_visual_context=(
                                self.state.context_enabled
                                and 0 <= time.time() - self.state.context_at <= 45
                            )
                            or (
                                self.state.camera_status == "active"
                                and 0 <= time.time() - self.state.camera_frame_at <= 5
                            ),
                        )
                        if question:
                            return {
                                "status": "failed",
                                "code": "clarification_required",
                                "message": question,
                                "speech_guidance": "只用一句短问题请用户确认游戏或Boss名字，"
                                    "不继续检索，不编造当前画面。",
                            }

                    async def progress(view: WebResearchView) -> bool:
                        return await self._publish_web_research(view, interaction)

                    search = await self.web_research.research(
                        query,
                        count=data.get("count", 5),
                        scope=scope,
                        requested_version=data.get("game_version", ""),
                        observer=progress,
                        preferred_sites=preferred_game_sites(query)
                        if isinstance(query, str)
                        else (),
                    )
                    return dict(search)
                result = await self.web_research.read(data.get("url"), scope=scope)
                previous = self.state.web_research
                sources = ([source.copy() for source in previous["sources"]]
                           if previous and previous["interaction_id"] == scope else [])
                url = result.get("url", "")
                if url:
                    sources = [source for source in sources if source["url"] != url]
                    sources.append(
                        {
                            "title": result.get("title", "网页资料"),
                            "url": url,
                            "published_at": None,
                            "site_name": None,
                            "read_status": "read",
                        }
                    )
                await self._publish_web_research(
                    {
                        "session_id": "",
                        "interaction_id": scope,
                        "stage": "ready" if result["status"] == "succeeded" else "failed",
                        "query": "阅读网页",
                        "requested_version": previous["requested_version"]
                        if previous and previous["interaction_id"] == scope
                        else "",
                        "message": result["message"],
                        "retrieved_at": result.get("retrieved_at", ""),
                        "sources": sources[-8:],
                    },
                    interaction,
                )
                return dict(result)
            if name == "set_game_companion_mode":
                enabled = data.get("enabled")
                if type(enabled) is not bool:
                    return {"status": "failed", "message": "请明确开启或关闭陪玩模式"}
                game = data.get("game")
                if game == "lol" or (game is None and self.state.lol_companion_enabled):
                    return await self.set_companion_session("lol", enabled)
                if game == "wuwa":
                    return await self.set_companion_session("wuwa", enabled)
                if game is not None:
                    return {"status": "failed", "message": "可选择 LoL 或《鸣潮》陪玩"}
                return self.set_game_companion_mode(enabled)
            if name == "run_task":
                capability = data.get(
                    "capability",
                    self.execution_service.clarification_capability(interaction) or "desktop",
                )
                if not isinstance(capability, str) or capability not in {"desktop", "wechat"}:
                    return {"status": "failed", "message": "Unknown task capability"}
                if capability == "wechat" and self.wechat_tools is None:
                    return {
                        "status": "blocked",
                        "message": "微信集成未启用，不能改用 CU 操作微信。",
                    }
                # The persisted User Final is authoritative. Qwen only decides
                # whether to delegate; it must not rewrite the request that
                # becomes the Codex user turn. Keep the argument as a fallback
                # for direct/internal callers without a Product Interaction.
                query = (interaction.user_event.content
                         if interaction and interaction.user_event.content
                         else data.get("goal", ""))
                exclusion = delegation_exclusion(query) if isinstance(query, str) else None
                if exclusion is not None:
                    return {
                        "status": "not_delegated",
                        "reason": exclusion,
                        "message": "当前是聊天或未明确的请求，未创建新任务。"
                        "请自然回应或询问用户想做什么。",
                    }
                accepted = await self.execution_service.start(
                    query, interaction=interaction,
                    capability="wechat" if capability == "wechat" else "desktop")
                return accepted
            if name == "remember_memory":
                if interaction and requests_visual_memory(interaction.user_event.content or ""):
                    return await self.memory.remember_screen(
                        user_request=interaction.user_event.content or "",
                        session_id=interaction.session.session_id,
                        interaction_id=interaction.interaction_id,
                        source_event_id=interaction.user_event.event_id,
                        requested_at=interaction.user_event.occurred_at)
                return await self.memory.remember(
                    data["content"], source="voice_explicit",
                    session_id=(interaction.session.session_id if interaction else ""),
                    interaction_id=(interaction.interaction_id if interaction else ""),
                    source_event_ids=((interaction.user_event.event_id,)
                                      if interaction else ()))
            if name == "recall_memory":
                recall: MemoryRecall = await self.memory.recall(data["query"])
                public: dict[str, object] = {
                    "status": recall["status"],
                    "message": recall["message"],
                    "memories": recall["memories"],
                }
                if support := recall.get("supporting_memories"):
                    public["memories"] = ordered_recall_sources(
                        recall["memories"], support, recall.get("trace", {}).get("source_order"))
                if "grounding" in recall:
                    public["grounding"] = recall["grounding"]
                if data.get("look_at_source") is True:
                    selected = next((item for item in recall["memories"]
                                     if (item.get("metadata") or {}).get("evidence_id")), None)
                    if selected and selected["id"]:
                        public["source_observation"] = await self.memory.look_at_source(
                            selected["id"], data["query"]
                        )
                public["speech_guidance"] = (
                    "用检索原文回答。涉及多条记忆时核对人物、事件和时间。"
                    "候选 ID 仍可用于查看和删除。只用一两句，不念 ID。"
                    "区分用户原话、助手旧回复、任务结果、画面观察和推断。"
                )
                return public
            if name == "forget_memory":
                return await self.forget_memory(data["memory_ids"])
            if name == "curate_memory":
                return await self.memory.curate_memory(
                    data["instruction"],
                    session_id=interaction.session.session_id if interaction else "",
                    interaction_id=interaction.interaction_id if interaction else "",
                    source_event_id=interaction.user_event.event_id if interaction else "",
                )
            if name == "find_skill":
                return await self.find_skills(
                    data.get("query", ""), limit=int(data.get("limit", 8)))
            if name == "prepare_skill":
                request = (interaction.user_event.content
                           if interaction and interaction.user_event.content
                           else data.get("request", ""))
                return await self.prepare_skill_draft(
                    request, interaction=interaction)
            if name == "install_skill_draft":
                return await self.install_skill_draft(
                    data.get("draft_id", ""), interaction=interaction)
            return {"status": "failed", "message": "未知的委托入口。"}
        except (MemoryUnavailable, OSError, ValueError, KeyError, TypeError, SyntaxError) as exc:
            return {"status": "failed", "message": str(exc)}

    async def _publish_background_result(
        self,
        *,
        session_id: str,
        interaction_id: str,
        operation_id: str,
        outcome: str,
        summary: str,
    ) -> None:
        item = await self.notification_outbox.enqueue(
            session_id=session_id, interaction_id=interaction_id,
            task_id=operation_id, outcome=outcome, summary=summary)
        if item is None or item.status == "delivered":
            return
        self.events.emit(
            "notification.pending", notification_id=item.notification_id,
            notification_text=item.summary, notification_unread=True,
            notification_source="", notification_sender="", notification_body="")
        if not await self._deliver_voice_notification(item):
            self._publish_system_notification(item)

    async def _task_terminal(
        self, *, interaction: InteractionContext | None, task_id: str, outcome: str, summary: str
    ) -> None:
        if interaction is None:
            return
        if outcome in {"completed", "succeeded"} and summary.strip():
            self.memory.task_completed(TaskMemoryResult(
                task_id=task_id, session_id=interaction.session.session_id,
                interaction_id=interaction.interaction_id,
                summary=summary, occurred_at=time.time(),
            ))
        item = await self.notification_outbox.enqueue(
            session_id=interaction.session.session_id,
            interaction_id=interaction.interaction_id,
            task_id=task_id, outcome=outcome, summary=summary)
        if item is None or item.status == "delivered":
            return
        self.events.emit(
            "notification.pending", notification_id=item.notification_id,
            notification_text=item.summary, notification_unread=True,
            notification_source="", notification_sender="", notification_body="")
        if not await self._deliver_voice_notification(item):
            self._publish_system_notification(item)

    async def _deliver_voice_notification(self, item: NotificationItem) -> bool:
        if not self.interaction_service.is_connected:
            return False
        await self.notification_outbox.claim(item.notification_id, "voice")
        accepted = await self.interaction_service.deliver_notification(item.payload())
        if accepted:
            return True
        await self.notification_outbox.retry(
            item.notification_id, "voice", "realtime_unavailable")
        return False

    def _publish_system_notification(self, item: NotificationItem) -> None:
        self.events.emit(
            "notification.system_requested",
            notification_id=item.notification_id,
            notification_text=item.summary,
            notification_unread=True)

    async def _voice_notification_event(self, kind: str, payload: dict[str, object]) -> None:
        notification_id = payload.get("notification_id", "")
        if not isinstance(notification_id, str) or not notification_id:
            return
        if kind == "playback_started":
            await self.acknowledge_notification(
                notification_id, "voice", "playback_started")
        elif kind == "delivery_interrupted":
            error = payload.get("error")
            item = await self.notification_outbox.retry(
                notification_id, "voice", error if isinstance(error, str) else "connection_closed")
            self._publish_system_notification(item)

    async def close(self) -> None:
        if self._closed:
            return
        if self.external_events is not None:
            await self.external_events.close()
        if self.lol_companion is not None:
            await self.lol_companion.close()
        if self.camera is not None:
            await self.camera.close()
        if self.game_news is not None:
            await self.game_news.close()
        await self.perception_service.close()
        await self.execution_service.close()
        for job in tuple(self.skill_jobs):
            job.cancel()
        if self.skill_jobs:
            await asyncio.gather(*self.skill_jobs, return_exceptions=True)
        self.skill_jobs.clear()
        await self.interaction_service.close()
        logger.info("closing memory")
        await self.memory.close()
        logger.info("memory closed")
        if self.context_observer is not None and hasattr(self.context_observer, "flush"):
            await asyncio.to_thread(self.context_observer.flush)
        for resource in reversed(self.runtime_resources):
            logger.info("closing resource %s", type(resource).__name__)
            await resource.close()
        self._closed = True
