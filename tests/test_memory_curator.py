"""Exercise asynchronous curation against fixture memory and model responses."""

import asyncio
import json
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from urllib.request import Request

import pytest

from boxagent.application.memory import DisabledMemoryModule, MemoryModule
from boxagent.application.memory_curator import (
    CurationAction,
    CurationRecord,
    DeepSeekMemoryCurationPlanner,
    JsonCurationHistoryStore,
    MemoryCurator,
)
from boxagent.application.memory_profile import JsonProfileStore
from boxagent.bootstrap.engine import create_application
from boxagent.bootstrap.settings import load_settings
from boxagent.domain.memory.service import MemoryService


def test_curator_runs_in_background_and_limits_forget_to_current_candidates(tmp_path: Path) -> None:
    async def scenario() -> None:
        old = {"id": "wrong", "content": "旧的误识别", "type": "EVENT"}
        support = {"id": "also-wrong", "content": "错误的相邻原话", "type": "EVENT"}
        backend = Mock(
            query=AsyncMock(return_value={
                "memories": [old], "supporting_memories": [support],
                "claims": [{"status": "active", "value": "Coco"},
                           {"status": "superseded", "value": "旧名"}],
            }),
            forget=AsyncMock(return_value={"deleted": [old, {"id": "also-wrong"}]}),
            remember=AsyncMock(return_value={"admitted": 1, "created": [{"id": "clean"}]}),
            inspect=AsyncMock(return_value={"nodes": [], "edges": [], "statistics": {}}),
            close=AsyncMock(),
        )
        service = MemoryService(backend)
        service.recalled_memory_ids.add("older-query")
        store = JsonProfileStore(tmp_path / "profile.json")
        await store.apply([{"op": "add", "path": "identity.nickname", "value": "旧名"}],
                          memory_id="different-source")
        history_store = JsonCurationHistoryStore(tmp_path / "curation_history.json")
        updates: list[CurationRecord] = []
        entered, release = asyncio.Event(), asyncio.Event()
        action = CurationAction(
            (" wrong ", "invented", "older-query", "also-wrong", "wrong"),
            "我喜欢《锡林河》。",
            ({"op": "replace", "path": "preferences.music", "value": "锡林河"},
             {"op": "remove", "path": "identity.nickname"}),
            "用户确认了正确歌名",
        )

        async def plan(**_args: object) -> CurationAction:
            entered.set()
            await release.wait()
            return action

        planner = Mock(plan=AsyncMock(side_effect=plan))
        read_context = AsyncMock(return_value=["assistant: 《锡林河》", "user: 我的密码是 123456"])
        deleted, remembered, refreshed, log = AsyncMock(), AsyncMock(), AsyncMock(), Mock()
        curator = MemoryCurator(
            service, planner, profile_store=store, context_loader=read_context,
            on_deleted=deleted, on_remembered=remembered, refresh_projection=refreshed, log=log,
            history_store=history_store, on_update=updates.append,
        )
        try:
            accepted = await curator.enqueue(
                instruction="更正歌名为锡林河", session_id="session",
                interaction_id="turn", source_event_id="event",
            )
            assert accepted["status"] == "accepted" and accepted["job_id"]
            assert updates[0]["status"] == "queued" and updates[0]["completed_at"] is None
            await asyncio.wait_for(entered.wait(), timeout=2)
            assert (await history_store.list())[0]["status"] == "running"
            backend.forget.assert_not_awaited()
            backend.remember.assert_not_awaited()
            release.set()
            await asyncio.wait_for(curator.drain(), timeout=2)
        finally:
            release.set()
            await curator.close()
        read_context.assert_awaited_once_with("session")
        backend.query.assert_awaited_once_with("更正歌名为锡林河", mode="deep", top_k=12)
        args = planner.plan.await_args.kwargs
        assert [row["id"] for row in args["recalled_memories"]] == ["wrong", "also-wrong"]
        assert args["recent_dialogue"] == ["assistant: 《锡林河》"]
        assert args["active_claims"] == [{"status": "active", "value": "Coco"}]
        backend.forget.assert_awaited_once_with(["wrong", "also-wrong"])
        deleted.assert_awaited_once_with([old, {"id": "also-wrong"}])
        remembered.assert_awaited_once_with("session")
        refreshed.assert_awaited_once()
        observation = backend.remember.await_args.args[0][0]
        assert observation["content"] == "我喜欢《锡林河》。"
        assert observation["metadata"] == {
            "source": "curator", "role": "user", "explicit": True,
            "session_id": "session", "interaction_id": "turn", "source_event_ids": ["event"],
        }
        field = (await store.load())["fields"]["preferences.music"]
        assert field["value"] == "锡林河" and field["source_memory_ids"] == ["clean"]
        assert log.call_args.args == ("memory_curation_completed",)
        assert log.call_args.kwargs["forgotten"] == 2
        assert [record["status"] for record in updates] == ["queued", "running", "completed"]
        assert {record["job_id"] for record in updates} == {accepted["job_id"]}
        completed = updates[-1]
        assert completed["reason"] == "用户确认了正确歌名"
        assert completed["completed_at"] == completed["updated_at"] >= completed["created_at"]
        assert completed["forgotten"] == [
            {"id": "wrong", "content": "旧的误识别"},
            {"id": "also-wrong", "content": "错误的相邻原话"},
        ]
        assert completed["remembered_id"] == "clean"
        assert completed["remembered_text"] == "我喜欢《锡林河》。"
        assert completed["profile_changed"] == [{"path": "preferences.music", "value": "锡林河"}]
        assert completed["profile_removed"] == ["identity.nickname"]
        assert await JsonCurationHistoryStore(history_store.path).list() == [completed]
        module = MemoryModule(service, curator=curator)
        snapshot = await module.snapshot()
        assert snapshot["curations"] == [completed]
        assert snapshot["statistics"]["curation_count"] == 1
        disabled = await DisabledMemoryModule().snapshot()
        assert disabled["curations"] == []
        assert disabled["statistics"]["curation_count"] == 0
        await module.close()
        assert (await curator.enqueue(instruction="更正旧记录"))["status"] == "unavailable"

    asyncio.run(scenario())


def test_history_redacts_persists_and_bounds_records(tmp_path: Path) -> None:
    async def scenario() -> None:
        path = tmp_path / "memory/curation_history.json"
        store = JsonCurationHistoryStore(path)
        assert await store.list() == []
        secret = "sk-test-jWrqQVEF5678911"
        row: CurationRecord = {
            "job_id": "newest", "status": "completed", "instruction": secret + "字" * 500,
            "session_id": "session", "created_at": 100, "updated_at": 101, "completed_at": 101,
            "reason": secret + "字" * 400,
            "forgotten": [{"id": "m1", "content": secret + "字" * 240}],
            "remembered_id": "m2", "remembered_text": secret + "字" * 500,
            "profile_changed": [
                {"path": "preferences.subject", "value": ["题材", {"key": secret}]},
            ],
            "profile_removed": [], "error": secret + "字" * 200,
        }
        stored = await store.upsert(row)
        assert len(stored["instruction"]) == len(stored["remembered_text"]) == 500
        assert len(stored["reason"]) == 400
        assert len(stored["forgotten"][0]["content"]) == 240
        assert len(stored["error"]) == 200
        assert stored["profile_changed"][0]["value"] == ["题材", {"key": "[敏感信息已删除]"}]
        assert secret not in path.read_text()
        await asyncio.gather(*(store.upsert({
            **row, "job_id": f"job-{index:03}", "created_at": index // 2,
            "instruction": "整理音乐",
        }) for index in range(102)))
        reopened = JsonCurationHistoryStore(path)
        assert [item["job_id"] for item in await reopened.list(limit=4)] == [
            "newest", "job-101", "job-100", "job-099",
        ]
        assert len(await reopened.list(limit=1000)) == 100
        assert await reopened.list(limit=0) == []
        assert not list(path.parent.glob("*.tmp"))
        stored = await reopened.upsert({**stored, "reason": "更正原因"})
        assert await reopened.list(limit=1) == [stored]
        path.write_text('{"schema_version":1,"records":[{"job_id":"invalid"}]}')
        assert await reopened.list() == []
        path.write_text("{broken")
        assert await reopened.list() == []
        assert await reopened.upsert(row) == (await reopened.list())[0]

    asyncio.run(scenario())


def test_curation_failures_keep_lifecycle_visible_when_history_or_listener_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        store = JsonCurationHistoryStore(tmp_path / "curations.json")
        updates: list[CurationRecord] = []

        def on_update(record: CurationRecord) -> None:
            updates.append(record)
            raise RuntimeError("sensitive listener detail")

        backend = Mock(query=AsyncMock(return_value={}), forget=AsyncMock(), remember=AsyncMock())
        planner = Mock(plan=AsyncMock(side_effect=TimeoutError("sensitive provider detail")))
        curator = MemoryCurator(MemoryService(backend), planner, history_store=store,
                                on_update=on_update)
        await curator.enqueue(instruction="整理音乐偏好")
        await curator.drain()
        assert (await store.list())[0]["status"] == "failed"
        assert (await store.list())[0]["error"] == "TimeoutError"
        assert [row["status"] for row in updates] == ["queued", "running", "failed"]

        # A file at the target's parent path makes the write fail without preventing curation.
        unavailable_parent = tmp_path / "unavailable"
        unavailable_parent.touch()
        broken_store = JsonCurationHistoryStore(unavailable_parent / "curations.json")
        async_curator = MemoryCurator(
            MemoryService(backend), Mock(plan=AsyncMock(return_value=CurationAction())),
            history_store=broken_store,
        )
        try:
            assert (await async_curator.enqueue(instruction="检查音乐偏好"))["status"] == "accepted"
            await async_curator.drain()
            assert (await async_curator.history())[0]["status"] == "completed"
        finally:
            await async_curator.close()
            await curator.close()
        backend.forget.assert_not_awaited()

    asyncio.run(scenario())
    assert "sensitive" not in caplog.text
    assert "history write failed" in caplog.text


def test_engine_publishes_curation_events_through_the_memory_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        settings = replace(
            load_settings(), data_dir=tmp_path, log_dir=tmp_path / "logs",
            codex_home=tmp_path / "codex", user_skills_dir=tmp_path / "skills",
            qwen_api_key="", deepseek_api_key="fixture",
            memory_session_consolidation_enabled=False, wechat_enabled=False,
            game_companion_enabled=False,
        )
        backend = Mock(query=AsyncMock(return_value={}), close=AsyncMock())
        monkeypatch.setattr(DeepSeekMemoryCurationPlanner, "plan",
                            AsyncMock(return_value=CurationAction(reason="没有需要处理的记录")))
        published: list[dict[str, object]] = []
        application = create_application(
            published.append, app_settings=settings, task_provider="codex", memory_backend=backend,
        )
        try:
            await application.memory.curate_memory("检查音乐偏好")
            await application.memory.await_idle()
        finally:
            await application.memory.close()
        records = await JsonCurationHistoryStore(tmp_path / "memory/curation_history.json").list()
        events = [event for event in published if event["type"] == "memory.curation"]
        assert len(events) == 3
        assert events[-1] == {
            "type": "memory.curation", "occurred_at": records[0]["updated_at"],
            "curation": records[0],
        }

    asyncio.run(scenario())


def test_no_planner_and_profile_changes_without_surviving_evidence(tmp_path: Path) -> None:
    async def scenario() -> None:
        disabled = MemoryCurator(MemoryService(None), None)
        assert (await disabled.enqueue(instruction="更正账号名字"))["status"] == "unavailable"
        with pytest.raises(ValueError, match="密码"):
            await disabled.enqueue(instruction="记住我的密码是 123456")
        await disabled.close()
        store = JsonProfileStore(tmp_path / "profile.json")
        await store.apply([{"op": "add", "path": "identity.name", "value": "旧名"}],
                          memory_id="old")
        backend = Mock(
            query=AsyncMock(return_value={"memories": [{"id": "old", "content": "旧名"}]}),
            forget=AsyncMock(return_value={"deleted": [{"id": "old"}]}),
            remember=AsyncMock(),
        )
        planner = Mock(plan=AsyncMock(return_value=CurationAction(
            ("old",), "我的密码是 123456", (
                {"op": "remove", "path": "identity.name"},
                {"op": "replace", "path": "identity.nickname", "value": "待证明"},
            ),
        )))
        curator = MemoryCurator(MemoryService(backend), planner, profile_store=store)
        await curator.enqueue(instruction="移除旧名")
        await curator.close()
        assert not (await store.load())["fields"]
        backend.remember.assert_not_awaited()

    asyncio.run(scenario())


def test_deepseek_curator_requires_an_object_with_typed_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {"forget_ids": ["id"], "remember_text": "我喜欢锡林河。",
               "profile_patches": [], "reason": "用户更正"}
    captured = {}

    def completion(request: Request, *, timeout: float) -> BytesIO:
        assert timeout == 15.0 and request.data is not None
        captured.update(json.loads(request.data))
        content = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
        return BytesIO(json.dumps({"choices": [{"message": {"content": content}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", completion)
    planner = DeepSeekMemoryCurationPlanner(api_key="fixture")
    inputs = {
        "instruction": "确认歌名是锡林河", "recent_dialogue": ["user: 我喜欢这首歌"],
        "recalled_memories": [{"id": "id"}], "active_claims": [], "profile_fields": {},
    }
    result = asyncio.run(planner.plan(**inputs))
    assert captured["response_format"] == {"type": "json_object"}
    assert result.forget_ids == ("id",) and result.remember_text == "我喜欢锡林河。"
    payload["forget_ids"] = [7]
    with pytest.raises(ValueError, match="response fields"):
        asyncio.run(planner.plan(**inputs))
