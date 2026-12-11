"""Automatic admission stays auditable without exposing sensitive observations."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from boxagent.application.memory import DisabledMemoryModule, MemoryModule
from boxagent.application.memory_admission import AdmissionRecord, JsonAdmissionHistoryStore
from boxagent.bootstrap.engine import create_application
from boxagent.bootstrap.settings import load_settings
from boxagent.domain.memory.contracts import BackendRecord
from boxagent.domain.memory.models import TaskMemoryResult
from boxagent.domain.memory.service import MemoryService


def test_history_is_atomic_bounded_and_redacts_before_persisting(tmp_path: Path) -> None:
    async def scenario() -> None:
        path = tmp_path / "memory/admission_history.json"
        store = JsonAdmissionHistoryStore(path)
        assert await store.list() == []
        record: AdmissionRecord = {
            "job_id": "secret", "status": "rejected", "occurred_at": 101, "role": "user",
            "session_id": "session", "source_event_id": "source", "memory_id": "",
            "content": "private phrase omitted in full", "score": None, "reason": "secret",
            "signals": {},
        }
        await store.upsert(record)
        await asyncio.gather(*(store.upsert({
            **record, "job_id": f"job-{index:03}", "occurred_at": index // 2,
            "reason": "current_only",
            "content": "sk-fixture-secretABCDE1234 " + "字" * 350,
            "signals": {"current_only": .9, "unexpected": 1.0, "redundancy": float("nan")},
        }) for index in range(102)))
        reopened = JsonAdmissionHistoryStore(path)
        latest = await reopened.list(limit=3)
        assert [row["job_id"] for row in latest] == ["secret", "job-101", "job-100"]
        assert latest[0]["content"] == "[已拦截敏感信息]"
        assert len(latest[1]["content"]) == 300
        assert latest[1]["signals"] == {"current_only": .9}
        assert len(await reopened.list(limit=999)) == 100
        assert not list(path.parent.glob("*.tmp"))
        assert "private phrase" not in path.read_text()
        assert "sk-fixture" not in path.read_text()
        await reopened.upsert({**latest[1], "reason": "duplicate"})
        assert (await reopened.list(limit=2))[1]["reason"] == "duplicate"
        legacy = dict(record)
        legacy.pop("role")
        path.write_text(json.dumps({"schema_version": 1, "records": [
            legacy, {**legacy, "job_id": "unknown-role", "role": "agent"},
        ]}))
        assert [row["role"] for row in await reopened.list()] == ["user", "user"]
        path.write_text("{invalid json")
        assert await reopened.list() == []

    asyncio.run(scenario())


def test_product_publishes_admission_and_secret_blocks(tmp_path: Path) -> None:
    async def scenario() -> None:
        settings = replace(
            load_settings(), data_dir=tmp_path, log_dir=tmp_path / "logs",
            codex_home=tmp_path / "codex", user_skills_dir=tmp_path / "skills",
            qwen_api_key="", deepseek_api_key="", memory_session_consolidation_enabled=False,
            wechat_enabled=False, game_companion_enabled=False,
        )
        published: list[dict[str, object]] = []

        async def remember(observations: list[BackendRecord]) -> BackendRecord:
            observation = observations[0]
            accepted = observation["content"] == "我喜欢爵士乐"
            decision = {
                "status": "admitted" if accepted else "rejected",
                "source_event_id": observation["metadata"]["source_event_id"],
                "memory_id": "m-jazz" if accepted else "",
                "score": .85 if accepted else 0.0,
                "reason": "admitted" if accepted else "one_off_request",
                "signals": {"recallable_evidence": .85} if accepted else {"one_off_request": .95},
            }
            return {"admitted": int(accepted), "rejected": int(not accepted),
                    "decisions": [decision]}

        backend = Mock(
            remember=AsyncMock(side_effect=remember), close=AsyncMock(),
            inspect=AsyncMock(return_value={"nodes": [], "edges": [], "statistics": {}}),
        )
        application = create_application(
            published.append, app_settings=settings, task_provider="codex", memory_backend=backend,
        )
        await application.conversation_service.start()
        assert isinstance(application.memory, MemoryModule) and application.memory._ingestion
        await application.memory._ingestion.start()
        try:
            for text in ("我喜欢爵士乐", "帮我现在放首歌", "我的密码是 secret123"):
                await application.conversation_service.begin_interaction(text)
                await application.memory.await_idle()
            snapshot = await application.memory.snapshot()
        finally:
            await application.memory.close()
        records = await JsonAdmissionHistoryStore(tmp_path / "memory/admission_history.json").list()
        assert snapshot["admissions"] == records
        assert snapshot["statistics"]["admission_count"] == 3
        assert backend.remember.await_count == 2
        by_reason = {row["reason"]: row for row in records}
        assert by_reason["admitted"]["memory_id"] == "m-jazz"
        assert by_reason["admitted"]["score"] == .85
        assert by_reason["one_off_request"]["signals"] == {"one_off_request": .95}
        assert by_reason["secret"]["content"] == "[已拦截敏感信息]"
        assert by_reason["secret"]["score"] is None
        assert all(row["session_id"] and row["source_event_id"] for row in records)
        live = [event for event in published if event["type"] == "memory.admission"]
        assert live == [
            {"type": "memory.admission", "occurred_at": row["occurred_at"], "admission": row}
            for row in reversed(records)
        ]
        assert "secret123" not in str(live)
        disabled = await DisabledMemoryModule().snapshot()
        assert disabled["admissions"] == []
        assert disabled["statistics"]["admission_count"] == 0

    asyncio.run(scenario())

def test_finalized_replies_and_task_results_are_separate_and_nonblocking(tmp_path: Path) -> None:
    async def scenario() -> None:
        settings = replace(
            load_settings(), data_dir=tmp_path, log_dir=tmp_path / "logs",
            codex_home=tmp_path / "codex", user_skills_dir=tmp_path / "skills",
            qwen_api_key="", deepseek_api_key="", memory_session_consolidation_enabled=False,
            wechat_enabled=False, game_companion_enabled=False,
        )
        started, release = asyncio.Event(), asyncio.Event()
        decisions: list[str] = []
        published: list[dict[str, object]] = []

        async def assistant(observation: BackendRecord, *, user_text: str) -> BackendRecord:
            assert user_text == "怎样核对文件？"
            content = observation["content"]
            decisions.append(content)
            approved = content.startswith("使用")
            return {"admitted": int(approved), "rejected": int(not approved), "decisions": [{
                "source_event_id": observation["metadata"]["source_event_id"],
                "memory_id": "reply" if approved else "",
                "reason": "assistant_admitted" if approved else "assistant_gate_rejected",
                "score": .75 if approved else .74, "signals": {"grounded": .75},
            }]}

        async def task_worker(result: TaskMemoryResult) -> BackendRecord:
            started.set()
            await release.wait()
            return {"admitted": 1, "rejected": 0, "reason": "task_result", "decisions": [{
                "source_event_id": result.source_event_id, "memory_id": result.source_event_id,
                "score": 1.0, "signals": {},
            }]}

        backend = Mock(
            remember=AsyncMock(return_value={
                "admitted": 1, "rejected": 0, "created": [{"id": "u"}],
            }),
            observe_assistant_message=AsyncMock(side_effect=assistant),
            record_task_result=AsyncMock(side_effect=task_worker), close=AsyncMock(),
        )
        app = create_application(
            published.append, app_settings=settings, task_provider="codex", memory_backend=backend,
        )
        conversation = app.conversation_service
        await conversation.start()
        memory = app.memory
        assert isinstance(memory, MemoryModule)
        ingestion = memory._ingestion
        assert ingestion is not None
        notify = AsyncMock()
        ingestion._on_admitted = notify
        projector = Mock(observe=AsyncMock())
        memory._service.profile_projector = projector
        await ingestion.start()
        try:
            for reply in ("使用 sha256 校验源文件与复制品。", "我暂时没有可用办法。"):
                interaction = await conversation.begin_interaction("怎样核对文件？")
                await conversation.append_assistant_message(
                    interaction, reply, runtime="qwen_realtime",
                )
                await conversation.finish_interaction(
                    interaction, status="succeeded", runtime="qwen_realtime",
                )
            interrupted = await conversation.begin_interaction("怎样核对文件？")
            await conversation.finish_interaction(
                interrupted, status="interrupted", assistant_content="我已经生成了报告。",
            )
            interaction = await conversation.begin_interaction("请生成校验报告")
            await conversation.finish_interaction(
                interaction, status="succeeded", task_id="t1",
                assistant_content="已生成校验报告。",
                data={"outcome": "completed"},
            )
            await memory.await_idle()
            jobs = await ingestion.job_store.jobs()
            paired = [job for job in jobs if job.interaction_id == interaction.interaction_id]
            assert {job.admission_version for job in paired} == {
                ingestion.version, "jev-assistant-v1",
            }
            assert len({job.idempotency_key for job in paired}) == 2
            assert len(decisions) == 2  # The task's assistant transcript never reached the gate.
            await asyncio.wait_for(app._task_terminal(
                interaction=interaction, task_id="t1", outcome="succeeded",
                summary="已生成校验报告。",
            ), timeout=2)
            await asyncio.wait_for(started.wait(), timeout=2)
            assert any(row["type"] == "notification.system_requested" for row in published)
            await app._task_terminal(
                interaction=interaction, task_id="t1", outcome="succeeded",
                summary="已生成校验报告。",
            )
            await app._task_terminal(
                interaction=interaction, task_id="failed", outcome="failed",
                summary="生成报告失败。",
            )
            closing = asyncio.create_task(memory.close())
            await asyncio.sleep(0)
            assert not closing.done()
            release.set()
            await asyncio.wait_for(closing, timeout=2)
            assert notify.await_count == projector.observe.await_count == 4
            assert backend.record_task_result.await_count == 1
            records = await JsonAdmissionHistoryStore(
                tmp_path / "memory/admission_history.json",
            ).list()
            replies = [row for row in records if row["role"] == "assistant"]
            assert {row["reason"]: row["score"] for row in replies} == {
                "assistant_admitted": .75, "assistant_gate_rejected": .74,
                "assistant_uncertain": None,
            }
            tasks = [row for row in records if row["role"] == "task"]
            assert len(tasks) == 1 and tasks[0]["memory_id"] == "task:t1"
            assert published[-1]["type"] == "memory.admission"
        finally:
            release.set()
            await memory.close()

    asyncio.run(scenario())


def test_context_packet_attributes_user_assistant_and_task() -> None:
    async def scenario() -> None:
        backend = Mock(query=AsyncMock(return_value={"memories": [
            {"id": "user", "timestamp": None, "type": "EVENT", "content": "我要备份文件"},
            {"id": "assistant", "timestamp": None, "type": "EVENT", "content": "用哈希校验备份",
             "metadata": {"source": "automatic_assistant"}},
            {"id": "task:t1", "timestamp": None, "type": "EPISODE",
             "content": "备份已校验",
             "metadata": {"source": "task_result", "task_id": "t1", "role": "assistant"}},
        ]}))
        service = MemoryService(backend)
        memory = MemoryModule(service)
        packet = await memory.context_packet("备份怎么样？")
        rows = json.loads(packet.splitlines()[2])["evidence"]
        assert [(row["speaker"], row["source_kind"]) for row in rows] == [
            ("user", "user_message"), ("assistant", "assistant_reply"),
            ("assistant", "task_result"),
        ]
        assert rows[1]["content"].startswith("[助手曾回复]")
        assert rows[2]["content"].startswith("[任务执行结果]")
        assert "区分用户陈述、助手旧回复与任务结果" in packet
        recall = await memory.recall("备份怎么样？", mode="direct")
        assert recall["memories"][2]["metadata"]["task_id"] == "t1"

    asyncio.run(scenario())


def test_profile_forgets_deleted_node_ids_and_provenance_aliases() -> None:
    async def scenario() -> None:
        backend = Mock(forget=AsyncMock(return_value={"deleted": [
            {"id": "requested", "metadata": {"dia_id": "D1:1", "source_event_id": "event-a",
                                              "source_event_ids": ["event-a", "event-b", "", 5]}},
            {"id": "derived", "metadata": {"dia_id": "D1:1", "source_event_id": "event-b"}},
        ]}))
        projector = Mock(forget=AsyncMock())
        service = MemoryService(backend, profile_projector=projector)
        for delete_from_ui in (True, False):
            service.recalled_memory_ids.update(("requested", "derived", "untouched"))
            service.recalled_memory_content["derived"] = "Known auxiliary node"
            if delete_from_ui:
                result = await service.delete_node("requested")
            else:
                result = await service.forget(["requested"])
            assert result["status"] == "succeeded"
            assert {call.args[0] for call in projector.forget.await_args_list} == {
                "requested", "derived", "D1:1", "event-a", "event-b",
            }
            assert projector.forget.await_count == 5
            assert service.recalled_memory_ids == {"untouched"}
            assert "derived" not in service.recalled_memory_content
            projector.forget.reset_mock()

    asyncio.run(scenario())
