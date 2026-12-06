"""Exercise the product scheduler without a remote decision or extraction provider."""

import asyncio
import json
import threading
from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from urllib.request import Request

import pytest

from boxagent.application.memory import MemoryModule
from boxagent.application.memory_consolidation import MemoryConsolidationCoordinator
from boxagent.application.memory_ingestion import MemoryIngestionCoordinator
from boxagent.application.memory_profile import DeepSeekProfileConstructor
from boxagent.bootstrap.memory import create_memory_module
from boxagent.bootstrap.settings import load_settings
from boxagent.domain.conversation.models import ProductEvent
from boxagent.domain.memory.consolidation import (
    ConsolidationDeferred,
    ConsolidationPlan,
    ConsolidationSummary,
    SessionTurn,
)
from boxagent.domain.memory.contracts import BackendRecord
from boxagent.domain.memory.service import MemoryService
from boxagent.infrastructure.memory.jev_mem.client import JevMemWorker
from boxagent.infrastructure.memory.jev_mem.core.jev_mem_config import JevMemConfig
from boxagent.infrastructure.memory.jev_mem.deepseek_transport import DeepSeekSessionTransport
from boxagent.infrastructure.memory.jev_mem.local_extractor import DeepSeekSessionExtractor
from boxagent.infrastructure.memory.jev_mem.worker import JEV_PROFILE
from boxagent.infrastructure.persistence.json_consolidation_state import JsonConsolidationStateStore
from boxagent.infrastructure.persistence.json_memory_jobs import JsonMemoryJobStore


async def wait_until(predicate: Callable[[], bool]) -> None:
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.001)


def test_bootstrap_loads_only_bounded_non_secret_profile_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = [
        ProductEvent(
            sequence=i, event_id=str(i), type=kind, session_id="s1", occurred_at=i,
            role=role, content=content,
        )
        for i, (kind, role, content) in enumerate([
            ("message.final", "user", "旧历史"),
            *(("message.final", "assistant", f"第{i}句" + "字" * 260) for i in range(6)),
            ("message.final", "user", "我的密码是 secret123"),
            ("message.delta", "assistant", "还未结束"),
            ("message.final", "user", "我喜欢这首歌"),
            ("message.final", "assistant", "晚于原话的消息"),
        ], 1)
    ]
    propose = AsyncMock(return_value=[])
    monkeypatch.setattr(DeepSeekProfileConstructor, "propose", propose)
    module = create_memory_module(
        app_settings=replace(load_settings(), data_dir=tmp_path),
        conversation_store=Mock(read_events=AsyncMock(return_value=events)), runtime_host=Mock(),
        model="", provider="", log=Mock(), backend_override=Mock(),
    )

    async def scenario() -> None:
        projector = module._service.profile_projector
        assert projector is not None
        for source_event_id in (events[-2].event_id, "not-in-log"):
            await projector.observe({
                "id": "turn", "content": "我喜欢这首歌",
                "metadata": {"session_id": "s1", "source_event_id": source_event_id},
            })

    asyncio.run(scenario())
    anchored, fallback = [call.kwargs["recent_context"] for call in propose.await_args_list]
    assert len(anchored) == len(fallback) == 6
    assert anchored[0].startswith("assistant: 第1句")
    assert len(anchored[0]) == len("assistant: ") + 240
    assert anchored[-1] == "assistant: 晚于原话的消息"
    assert fallback[-1] == "assistant: 晚于原话的消息"
    assert all("密码" not in line and "我喜欢这首歌" not in line for line in anchored + fallback)


def test_same_turn_reply_context_is_shared_by_profile_and_deepseek(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = [
        ProductEvent(
            sequence=i, event_id=str(i), type="message.final", session_id="s1",
            occurred_at=i, interaction_id=interaction_id, role=role, content=content,
        )
        for i, (role, interaction_id, content) in enumerate([
            ("user", "turn", "我喜欢西林和"),
            ("assistant", "other", "别的会话内容"),
            ("assistant", "turn", "验证码是 123456"),
            ("assistant", "turn", "你喜欢《锡林河》。"),
            ("user", None, "我喜欢这首歌"),
            ("assistant", None, "这首歌是《锡林河》。"),
            ("user", None, "后面的话"),
            ("user", None, "此轮没有助手"),
            ("user", None, "下轮"),
            ("assistant", None, "不能错配给上一轮"),
        ], 1)
    ]
    turns = (
        SessionTurn("m1", "s1", "user", "", "我喜欢西林和", source_event_ids=("1",)),
        SessionTurn("m2", "s1", "user", "", "我喜欢这首歌", source_event_ids=("5",)),
        SessionTurn("m3", "s1", "user", "", "此轮没有助手", source_event_ids=("8",)),
    )
    baseline = [asdict(turn) for turn in turns]
    propose = AsyncMock(return_value=[])
    monkeypatch.setattr(DeepSeekProfileConstructor, "propose", propose)
    backend = JevMemWorker(command=["unused"], cache_dir=tmp_path)
    monkeypatch.setattr(backend, "consolidation_available", lambda: True)
    module = create_memory_module(
        app_settings=replace(load_settings(), data_dir=tmp_path, deepseek_api_key="fixture"),
        conversation_store=Mock(read_events=AsyncMock(return_value=events)),
        runtime_host=Mock(), model="", provider="", log=Mock(), backend_override=backend,
    )
    plan = ConsolidationPlan("default", "s1", {}, [], [])
    extractor = Mock(extract_session=Mock(return_value=plan))

    async def scenario() -> None:
        assert module._consolidation is not None
        assert await module._consolidation._extract(extractor, turns, "default", "s1") is plan
        projector = module._service.profile_projector
        assert projector is not None
        await projector.observe({
            "content": "我喜欢西林和",
            "metadata": {"session_id": "s1", "source_event_ids": ["1"]},
        })

    asyncio.run(scenario())
    extractor.extract_session.assert_called_once_with(
        turns, scope="default", session_id="s1",
        assistant_replies={"m1": "你喜欢《锡林河》。", "m2": "这首歌是《锡林河》。"},
    )
    assert [asdict(turn) for turn in turns] == baseline
    assert propose.await_args.kwargs["recent_context"] == ["assistant: 你喜欢《锡林河》。"]


class Backend:
    def __init__(self) -> None:
        self.live = [
            SessionTurn("first", "s1", "user", "2026-12-05", "I work in a pottery studio."),
            SessionTurn("second", "s1", "user", "2026-12-06", "I mix glazes on Fridays."),
        ]
        self.snapshots = 0
        self.commits: list[tuple[SessionTurn, ...]] = []

    def consolidation_available(self) -> bool:
        return True

    async def session_turns(self, scope: str, session_id: str) -> list[SessionTurn]:
        self.snapshots += 1
        return self.live.copy()

    async def consolidate_session(
        self, plan: ConsolidationPlan, turns: Sequence[SessionTurn], *, idle_only: bool = False,
    ) -> ConsolidationSummary:
        assert idle_only
        self.commits.append(tuple(turns))
        return {"turns_updated": len(turns), "links_created": 0, "claims_upserted": 0,
                "cards_upserted": 0, "revision": len(self.commits)}

    async def remember(self, observations: list[BackendRecord]) -> BackendRecord:
        raw = observations[0]
        metadata = raw["metadata"]
        turn = SessionTurn(
            "remembered", metadata["session_id"], "user", "2026-12-07", raw["content"]
        )
        self.live.append(turn)
        return {"admitted": 1, "created": [{"id": turn.source_id, "metadata": metadata}]}

    async def forget(self, memory_ids: list[str]) -> BackendRecord:
        deleted = [turn for turn in self.live if turn.source_id in memory_ids]
        self.live = [turn for turn in self.live if turn.source_id not in memory_ids]
        return {"deleted": [{"id": turn.source_id, "metadata": {"session_id": turn.session_id}}
                            for turn in deleted]}

    async def health(self) -> BackendRecord:
        return {"status": "ready"}

    async def query(self, question: str, *, top_k: int = 5, mode: str = "deep") -> BackendRecord:
        return {"memories": [], "evidence": "Existing raw evidence"}

    async def inspect(
        self, *, query: str = "", selected_id: str | None = None,
        node_limit: int = 100, edge_limit: int = 200,
    ) -> BackendRecord:
        return {}

    async def save(self) -> BackendRecord:
        return {}

    async def close(self) -> None:
        pass


class Extractor:
    def __init__(self) -> None:
        self.calls: list[tuple[SessionTurn, ...]] = []

    def extract_session(
        self, turns: Sequence[SessionTurn], *, scope: str, session_id: str,
    ) -> ConsolidationPlan:
        self.calls.append(tuple(turns))
        return ConsolidationPlan(scope, session_id, {}, [], [])


def test_defaults_and_product_opt_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BOXAGENT_PACKAGED", "1")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    for name in ("BOXAGENT_MEMORY_SESSION_CONSOLIDATION",
                 "BOXAGENT_MEMORY_CONSOLIDATION_IDLE_SECONDS",
                 "BOXAGENT_MEMORY_CONSOLIDATION_MIN_TURNS", "BOXAGENT_JEV_USE_CLAIMS_CARDS"):
        monkeypatch.delenv(name, raising=False)
    settings = replace(load_settings(), data_dir=tmp_path)
    assert settings.memory_session_consolidation_enabled is True
    assert settings.memory_consolidation_idle_seconds == 60.0
    assert settings.memory_consolidation_min_turns == 6
    assert JevMemConfig().use_claims_and_cards is False
    assert JevMemConfig.load(JEV_PROFILE).use_claims_and_cards is True
    assert JevMemConfig.load(JEV_PROFILE).admission_enabled is True

    def health_config(*, enabled: bool = True) -> bool:
        # Keep session composition real and stub only worker I/O.
        backend = JevMemWorker(command=["unused"], cache_dir=tmp_path)

        async def health() -> BackendRecord:
            return {"status": "ready"}

        monkeypatch.setattr(backend, "health", health)
        config = replace(settings, memory_session_consolidation_enabled=enabled)
        module = create_memory_module(
            app_settings=config, conversation_store=Mock(), runtime_host=Mock(), model="",
            provider="", log=Mock(), backend_override=backend,
        )
        return bool(asyncio.run(module.health())["consolidation"]["enabled"])

    assert health_config()
    assert not health_config(enabled=False)
    monkeypatch.setenv("BOXAGENT_JEV_USE_CLAIMS_CARDS", "0")
    assert not JevMemConfig.load(JEV_PROFILE).use_claims_and_cards
    assert not health_config()
    monkeypatch.setenv("BOXAGENT_MEMORY_SESSION_CONSOLIDATION", "0")
    monkeypatch.setenv("BOXAGENT_MEMORY_CONSOLIDATION_IDLE_SECONDS", "0.25")
    monkeypatch.setenv("BOXAGENT_MEMORY_CONSOLIDATION_MIN_TURNS", "1")
    settings = load_settings()
    assert not settings.memory_session_consolidation_enabled
    assert settings.memory_consolidation_idle_seconds == 0.25
    assert settings.memory_consolidation_min_turns == 1
    for invalid in ("0", "-1", "nan", "inf"):
        monkeypatch.setenv("BOXAGENT_MEMORY_CONSOLIDATION_IDLE_SECONDS", invalid)
        with pytest.raises(ValueError, match="BOXAGENT_MEMORY_CONSOLIDATION_IDLE_SECONDS"):
            load_settings()
    monkeypatch.setenv("BOXAGENT_MEMORY_CONSOLIDATION_IDLE_SECONDS", "30")
    for invalid in ("0", "-1"):
        monkeypatch.setenv("BOXAGENT_MEMORY_CONSOLIDATION_MIN_TURNS", invalid)
        with pytest.raises(ValueError, match="BOXAGENT_MEMORY_CONSOLIDATION_MIN_TURNS"):
            load_settings()


def test_debounce_pending_jobs_and_fast_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import boxagent.application.memory_consolidation as scheduling

    monkeypatch.setattr(scheduling, "_DEFER_SECONDS", 0.005)

    async def scenario() -> None:
        backend = Backend()
        extractor = Extractor()
        jobs = JsonMemoryJobStore(tmp_path)
        await jobs.start()
        job = await jobs.enqueue_job(session_id="s1", interaction_id="i1", source_hash="source")
        coordinator = MemoryConsolidationCoordinator(
            backend, jobs, JsonConsolidationStateStore(tmp_path / "state.json"),
            extractor=extractor, extractor_model="deepseek-flash", prompt_version="v1",
            idle_seconds=0.05, min_turns=2, log=Mock(),
        )
        module = MemoryModule(MemoryService(backend), consolidation=coordinator)
        await module.start()
        try:
            await coordinator.notify_session_activity("s1")
            async with asyncio.timeout(0.02):
                await module.await_idle()
            for status in ("pending", "running", "retry_wait"):
                await jobs.update_job(replace(job, status=status))
                await asyncio.sleep(0.055)
                assert backend.snapshots == 0 and not extractor.calls

            await coordinator.notify_session_activity("s1")
            await jobs.update_job(replace(job, status="completed"))
            await asyncio.sleep(0.03)
            coordinator.note_session_activity("s1")
            await asyncio.sleep(0.03)
            assert not extractor.calls
            await wait_until(lambda: bool(backend.commits))
            await module.await_idle()
            assert len(extractor.calls) == 1
        finally:
            await module.close()

    asyncio.run(scenario())


def test_dedup_restarts_reconciles_edits_and_deletions(tmp_path: Path) -> None:
    async def scenario() -> None:
        backend = Backend()
        extractor = Extractor()
        jobs = JsonMemoryJobStore(tmp_path)
        await jobs.start()
        path = tmp_path / "state.json"

        def coordinator() -> MemoryConsolidationCoordinator:
            return MemoryConsolidationCoordinator(
                backend, jobs, JsonConsolidationStateStore(path),
                extractor=extractor, extractor_model="deepseek-flash", prompt_version="v1",
                idle_seconds=0.001, min_turns=2, log=Mock(),
            )

        first = coordinator()
        await first.start()
        await first.notify_session_activity("s1")
        await wait_until(lambda: first.health()["pending_sessions"] == 0)
        await first.close()
        assert len(extractor.calls) == 1
        record = json.loads(path.read_text())["sessions"][0]
        assert record["extractor_model"] == "deepseek-flash"
        assert record["prompt_version"] == "v1"
        assert len(record["source_signatures"]) == 2
        assert record["revision"] == 1 and record["consolidated_at"] > 0
        assert backend.live[0].text not in path.read_text()

        resumed = coordinator()
        module = MemoryModule(MemoryService(backend), consolidation=resumed)
        await module.start()
        try:
            await wait_until(lambda: resumed.health()["pending_sessions"] == 0)
            assert len(extractor.calls) == 1
            await module.remember("An extra source", session_id="s1")
            await wait_until(lambda: resumed.health()["pending_sessions"] == 0)
            assert len(extractor.calls) == 2 and len(extractor.calls[-1]) == 3

            backend.live[1] = replace(
                backend.live[1], text="I mix glazes on Saturdays.", source_event_ids=("changed",)
            )
            await resumed.notify_session_activity("s1")
            await wait_until(lambda: resumed.health()["pending_sessions"] == 0)
            assert len(extractor.calls) == 3

            await module.delete_node("first")
            await wait_until(lambda: resumed.health()["pending_sessions"] == 0)
            assert len(extractor.calls) == 4
            assert all(turn.source_id != "first" for turn in extractor.calls[-1])

            await module.delete_node("second")
            await module.delete_node("remembered")
            await wait_until(lambda: resumed.health()["pending_sessions"] == 0)
            assert len(extractor.calls) == 4
            assert json.loads(path.read_text())["sessions"][0]["source_signatures"] == []
        finally:
            await module.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("failure", "code"), [(None, "missing_api_key"), (TimeoutError, "timeout"),
                          (RuntimeError, "consolidation_failed")],
)
def test_provider_failure_keeps_raw_memory_available(
    failure: type[Exception] | None, code: str, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    class FailingExtractor(Extractor):
        def extract_session(
            self, turns: Sequence[SessionTurn], *, scope: str, session_id: str,
        ) -> ConsolidationPlan:
            super().extract_session(turns, scope=scope, session_id=session_id)
            assert failure is not None
            raise failure("private-text credential")

    async def scenario() -> None:
        backend = Backend()
        jobs = JsonMemoryJobStore(tmp_path)
        await jobs.start()
        extractor = FailingExtractor() if failure else None
        log = Mock()
        path = tmp_path / "state.json"
        coordinator = MemoryConsolidationCoordinator(
            backend, jobs, JsonConsolidationStateStore(path),
            extractor=extractor, extractor_model="deepseek-flash", prompt_version="v1",
            idle_seconds=0.001, min_turns=2, log=log,
        )
        module = MemoryModule(MemoryService(backend), consolidation=coordinator)
        await module.start()
        try:
            assert (await module.remember("another memory", session_id="s1"))["admitted"] == 1
            await wait_until(lambda: coordinator.health()["failed_sessions"] == 1)
            await module.await_idle()
            assert (await module.recall("raw topic"))["evidence"] == "Existing raw evidence"
            assert (await module.prepare_context("raw topic"))["mode"] == "direct"
            assert not backend.commits and backend.snapshots == 1
            log.assert_any_call("memory_consolidation_failed", error=code, session_id="s1")
            assert json.loads(path.read_text())["sessions"][0]["error"] == code
            assert "private-text" not in path.read_text() + caplog.text + str(log.call_args_list)
        finally:
            await module.close()

    asyncio.run(scenario())


def test_committed_messages_schedule_only_after_admission(tmp_path: Path) -> None:
    async def scenario() -> None:
        backend = Backend()
        backend.live.clear()
        store = Mock()
        event = ProductEvent(
            1, "event-1", "message.final", "s1", 1740000000.0,
            interaction_id="interaction-1", role="user", content="I collect pottery.",
        )

        async def read_events(session_id: str) -> list[ProductEvent]:
            assert session_id == "s1"
            return [event]

        store.read_events = read_events
        path = tmp_path / "state.json"
        jobs = JsonMemoryJobStore(tmp_path)
        service = MemoryService(backend)
        extractor = Extractor()
        coordinator = MemoryConsolidationCoordinator(
            backend, jobs, JsonConsolidationStateStore(path),
            extractor=extractor, extractor_model="deepseek-flash", prompt_version="v1",
            idle_seconds=0.01, min_turns=1, log=Mock(),
        )
        ingestion = MemoryIngestionCoordinator(
            store, jobs, service=service, on_admitted=coordinator.notify_session_activity,
        )
        module = MemoryModule(service, ingestion=ingestion, consolidation=coordinator)
        await module.start()
        try:
            await module.user_message_committed(
                session_id="s1", interaction_id="rejected", event=event, source_hash="rejected",
            )
            await module.await_idle()
            assert not path.exists() and not backend.live
            await module.user_message_committed(
                session_id="s1", interaction_id="interaction-1", event=event,
                source_hash="admitted",
            )
            await module.await_idle()
            assert backend.live[0].text == event.content
            assert path.exists()
            await wait_until(lambda: coordinator.health()["pending_sessions"] == 0)
            assert extractor.calls == [tuple(backend.live)]
        finally:
            await module.close()

    asyncio.run(scenario())


def test_worker_yields_to_queries_before_extraction_and_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import boxagent.application.memory_consolidation as scheduling
    import boxagent.infrastructure.memory.jev_mem.client as worker_client

    monkeypatch.setattr(scheduling, "_DEFER_SECONDS", 0.005)
    monkeypatch.setattr(worker_client, "QUERY_COOLDOWN_SECONDS", 0.04)

    class PausedExtractor(Extractor):
        def __init__(self) -> None:
            super().__init__()
            self.entered = threading.Event()
            self.release = threading.Event()

        def extract_session(
            self, turns: Sequence[SessionTurn], *, scope: str, session_id: str,
        ) -> ConsolidationPlan:
            self.entered.set()
            assert self.release.wait(2)
            return super().extract_session(turns, scope=scope, session_id=session_id)

    async def scenario() -> None:
        backend = JevMemWorker(command=["unused"], cache_dir=tmp_path)
        snapshot = Backend().live
        operations: list[str] = []
        query_entered = asyncio.Event()
        release_query = asyncio.Event()

        async def exchange(operation: str, **_payload: object) -> BackendRecord:
            async with backend.lock:
                operations.append(operation)
                if operation == "query":
                    query_entered.set()
                    await release_query.wait()
                    return {"memories": []}
                if operation == "session_turns":
                    return {"turns": [asdict(turn) for turn in snapshot]}
                return {"turns_updated": 2, "links_created": 0, "claims_upserted": 0,
                        "cards_upserted": 0, "revision": 1}

        monkeypatch.setattr(backend, "_exchange", exchange)
        extractor = PausedExtractor()
        jobs = JsonMemoryJobStore(tmp_path)
        await jobs.start()
        coordinator = MemoryConsolidationCoordinator(
            backend, jobs, JsonConsolidationStateStore(tmp_path / "state.json"),
            extractor=extractor, extractor_model="deepseek-flash", prompt_version="v1",
            idle_seconds=0.001, min_turns=2, log=Mock(),
        )
        await coordinator.start()
        try:
            first = asyncio.create_task(backend.query("first", mode="direct"))
            await asyncio.wait_for(query_entered.wait(), 1)
            await coordinator.notify_session_activity("s1")
            with pytest.raises(ConsolidationDeferred):
                await backend.session_turns("default", "s1")
            await asyncio.sleep(0.02)
            assert operations == ["query"]
            release_query.set()
            await first
            assert not backend.consolidation_available()
            await wait_until(extractor.entered.is_set)
            assert not backend.lock.locked()
            assert operations == ["query", "session_turns"]

            query_entered.clear()
            release_query.clear()
            second = asyncio.create_task(backend.query("second", mode="direct"))
            await asyncio.wait_for(query_entered.wait(), 1)
            extractor.release.set()
            await wait_until(lambda: bool(extractor.calls))
            await asyncio.sleep(0.02)
            assert "consolidate_session" not in operations
            release_query.set()
            await second
            await wait_until(lambda: coordinator.health()["pending_sessions"] == 0)
            assert operations == ["query", "session_turns", "query", "consolidate_session"]
            assert len(extractor.calls) == 1
        finally:
            extractor.release.set()
            release_query.set()
            await coordinator.close()

    asyncio.run(scenario())


def test_production_deepseek_extractor_uses_grounded_session_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Request] = []

    def request(request: Request, *, timeout: float) -> BytesIO:
        calls.append(request)
        assert timeout == 15.0
        return BytesIO(json.dumps({
            "choices": [{
                "finish_reason": "stop", "message": {"content": json.dumps({
                    "turn_entities": {"first": ["pottery"], "invented": ["Neovim"]},
                    "claims": [], "cards": [],
                })},
            }],
            "usage": {"prompt_tokens": 30, "completion_tokens": 12, "prompt_cache_hit_tokens": 0},
        }).encode())

    monkeypatch.setattr("urllib.request.urlopen", request)
    transport = DeepSeekSessionTransport(api_key="test-key", base_url="https://deepseek.test/v1")
    extractor = DeepSeekSessionExtractor(transport, model="configured-model")
    plan = extractor.extract_session([
        SessionTurn("first", "s1", "user", "2026-12-06", "I make pottery.",
                    source_event_ids=("local-event-id",)),
    ], scope="default", session_id="s1")
    assert plan.turn_entities == {"first": ["pottery"]}
    assert len(calls) == 1
    sent = calls[0]
    assert sent.full_url == "https://deepseek.test/v1/chat/completions"
    assert sent.get_header("Authorization") == "Bearer test-key"
    assert isinstance(sent.data, bytes) and b"local-event-id" not in sent.data
    body = json.loads(sent.data)
    assert body["model"] == "configured-model"
    assert body["response_format"] == {"type": "json_object"}
    assert body["thinking"] == {"type": "disabled"}
    transport.close()
    with pytest.raises(RuntimeError, match="closed"):
        extractor.extract_session(Backend().live, scope="default", session_id="s1")
    assert len(calls) == 1
