"""只验证有风险的并发边界，不把真实系统验证替换成假成功。"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from boxagent.application.assistant import BoxAgentApplication
from boxagent.application.memory import MemoryModule
from boxagent.core.states import Snapshot, presentation_state
from boxagent.domain.interaction.delegation import DecisionAdvice, delegation_exclusion
from boxagent.domain.memory.service import MemoryService
from boxagent.infrastructure.runtimes.qwen.realtime import INSTRUCTIONS, TOOLS, QwenRealtimeSession


class HeldExecutor:
    def __init__(self, task_id):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.stopped = False

    async def run(self, goal, progress, approve):
        self.goal = goal
        self.started.set()
        await self.release.wait()
        return {"outcome": "completed", "summary": "已经完成用户目标", "evidence": []}

    async def cancel(self):
        self.stopped = True


class FakeMemory:
    def __init__(self):
        self.calls = []
        self.closed = False

    async def remember(self, observations):
        self.calls.append(("remember", observations))
        return {"admitted": 1, "rejected": 0, "memory_count": 1}

    async def query(self, question, *, top_k=5):
        self.calls.append(("query", question, top_k))
        return {"memories": [{"id": "memory-1", "content": "用户喜欢简洁回答",
                              "timestamp": None, "metadata": {"private": "not exposed"}}],
                "trace": {"controller": "fixture"}}

    async def inspect(self, *, query="", selected_id=None, node_limit=100, edge_limit=200):
        self.calls.append(("inspect", query, selected_id, node_limit, edge_limit))
        return {"nodes": [{"id": "memory-1", "type": "EVENT",
                           "content": "用户喜欢简洁回答", "timestamp": None,
                           "source": "voice_explicit"}],
                "edges": [], "selected_id": selected_id, "truncated": False,
                "statistics": {"node_count": 1, "edge_count": 0,
                               "matched_count": 1, "node_types": {"EVENT": 1},
                               "link_types": {}}}

    async def forget(self, memory_ids):
        self.calls.append(("forget", memory_ids))
        return {"deleted": [{"id": "memory-1", "content": "用户喜欢简洁回答",
                             "timestamp": None, "metadata": {"private": "not exposed"}}],
                "missing": [], "memory_count": 0}

    async def close(self):
        self.closed = True


class FakeSkillAuthoring:
    def __init__(self):
        self.installed = []
        self.prepared = []

    def find(self, query, *, limit=8):
        return [{"skill_id": "macos-music", "query": query, "limit": limit}]

    def begin(self, request, **context):
        self.prepared.append((request, context))
        return SimpleNamespace(draft_id="skd_0123456789abcdef")

    async def prepare(self, request, **context):
        return {"status": "preview", "request": request, "context": context,
                "draft": {"draft_id": "skd_0123456789abcdef",
                          "name": "测试 Skill"}}

    def fail(self, draft_id, error):
        raise AssertionError((draft_id, error))

    def install(self, draft_id, *, session_id=""):
        self.installed.append((draft_id, session_id))
        return {"status": "installed", "draft_id": draft_id}


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_avatar_action_is_validated_without_starting_desktop_task(self):
        result = await self.runtime.handle_tool("play_avatar_action", {"action": "dance"})
        self.assertEqual(result["status"], "requested")
        self.assertEqual(self.runtime.state.avatar_action, "dance")
        previous = self.runtime.state.avatar_action_id
        await self.runtime.handle_tool("play_avatar_action", {"action": "happy"})
        self.assertNotEqual(self.runtime.state.avatar_action_id, previous)
        rejected = await self.runtime.handle_tool("play_avatar_action", {"action": ["dance"]})
        self.assertEqual(rejected["status"], "failed")
        self.assertEqual(self.runtime.state.avatar_action, "happy")
        self.assertEqual(self.runtime.state.task, "idle")

    async def test_rejected_progress_call_does_not_queue_or_cancel_active_task(self):
        from boxagent.domain.conversation import ConversationService
        from boxagent.infrastructure.persistence import JsonlSessionStore
        with tempfile.TemporaryDirectory() as directory:
            conversation = ConversationService(JsonlSessionStore(Path(directory)))
            await conversation.start()
            self.runtime.conversation_service = conversation
            self.runtime.interaction_service.conversation = conversation
            await self._check_progress_calls()

    async def _check_progress_calls(self):
        await self.start_job()
        original = self.runtime.job
        original_task_id = self.runtime.state.task_id
        for query in ("？", "你现在在干嘛呢？", "我可以继续和你聊吗？不要操作或取消任务"):
            with self.subTest(query=query):
                await self.runtime.interaction_service._conversation_event(
                    "user_final", {"transcript": query}
                )
                service = self.runtime.interaction_service
                service.decisions[service.interaction.interaction_id] = DecisionAdvice(.01, .99, 0)
                result = await service._handle_tool("run_task", "{}")
                self.assertEqual(result["status"], "not_delegated")
                self.assertIs(self.runtime.job, original)
                self.assertEqual(self.runtime.state.task_id, original_task_id)
                self.assertEqual(len(self.runtime.execution_service.pending), 0)
                self.assertFalse(original.done())
        self.runtime.executor.release.set()
        await original

    def test_delegation_exclusions_preserve_contextual_confirmations_and_new_actions(self):
        for query in (
            "继续",
            "可以",
            "好",
            "播放",
            "打开计算器",
            "你现在在干嘛呢？再帮我放首歌",
            "🙂",
        ):
            with self.subTest(query=query):
                self.assertIsNone(delegation_exclusion(query))

    async def test_needs_input_preserves_question_without_failure_status(self):
        await self.start_job()
        self.runtime.executor.release.set()
        await self.runtime.job
        accepted = await self.runtime.handle_tool("run_task", {"goal": "帮我选首歌"})
        async def needs_input(*_args):
            return {
                "outcome": "needs_input",
                "summary": "你想听哪种风格？",
                "evidence": [],
                "steps": 0,
            }

        self.runtime.executor.run = needs_input
        await self.runtime.job
        self.assertEqual(accepted["status"], "accepted")
        self.assertEqual(self.runtime.state.task, "needs_input")
        self.assertEqual(self.runtime.state.assistant_text, "你想听哪种风格？")
        self.assertEqual(self.runtime.state.error, "")
        self.assertEqual(presentation_state(self.runtime.state), "idle")

    async def asyncSetUp(self):
        self.events = []
        self.runtime = BoxAgentApplication(self.events.append, HeldExecutor, None)

    async def asyncTearDown(self):
        await self.runtime.execution_service.close()

    async def start_job(self):
        accepted = await self.runtime.handle_tool(
            "run_task", {"goal": "帮我打开哔哩哔哩app然后随机点开播放一个视频"})
        await self.runtime.executor.started.wait()
        return accepted

    def use_memory_backend(self, backend):
        self.runtime.memory = MemoryModule(MemoryService(backend))
        self.runtime.interaction_service.memory = self.runtime.memory

    async def test_status_remains_responsive_while_tool_waits(self):
        accepted = await self.start_job()
        result = await asyncio.wait_for(self.runtime.handle_tool("task_status", {}), .1)
        self.assertEqual(result["status"], "running")
        self.assertEqual(accepted["status"], "accepted")
        self.assertFalse(self.runtime.job.done())
        self.runtime.executor.release.set()
        self.assertEqual((await self.runtime.job)["status"], "succeeded")

    async def test_voice_disconnect_does_not_cancel_task(self):
        await self.start_job()
        self.assertFalse(self.runtime.job.done())
        self.runtime.executor.release.set()
        await self.runtime.job
        self.assertEqual(self.runtime.state.task, "succeeded")

    async def test_cancel_stops_executor_and_never_reports_success(self):
        accepted = await self.start_job()
        result = await self.runtime.handle_tool("cancel_task", {})
        self.assertTrue(self.runtime.executor.stopped)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(accepted["status"], "accepted")
        self.assertEqual(self.runtime.last_result["status"], "cancelled")

    async def test_running_task_queues_second_executor_and_starts_it_afterward(self):
        await self.start_job()
        first_executor = self.runtime.executor
        first_job = self.runtime.job
        result = await self.runtime.handle_tool("run_task", {"goal": "打开计算器"})
        self.assertEqual(result["status"], "queued")
        self.assertEqual(result["position"], 1)
        self.assertIs(self.runtime.executor, first_executor)

        first_executor.release.set()
        await first_job
        second_executor = self.runtime.executor
        self.assertIsNot(second_executor, first_executor)
        await second_executor.started.wait()
        self.assertEqual(second_executor.goal, "打开计算器")
        await self.runtime.cancel_task()

    def test_speaking_has_priority_without_losing_background_state(self):
        state = Snapshot(task="running", speaking=True)
        self.assertEqual(presentation_state(state), "speaking")
        state.speaking = False
        self.assertEqual(presentation_state(state), "working")

    async def test_goal_is_forwarded_verbatim_without_classification(self):
        await self.start_job()
        self.assertEqual(self.runtime.executor.goal, "帮我打开哔哩哔哩app然后随机点开播放一个视频")
        await self.runtime.cancel_task()

    async def test_text_submission_returns_immediately_without_voice(self):
        goal = "帮我打开哔哩哔哩，随机播放一个视频"
        accepted = await asyncio.wait_for(self.runtime.submit_text(goal), .1)
        self.assertEqual(accepted["status"], "accepted")
        await self.runtime.executor.started.wait()
        self.assertEqual(self.runtime.executor.goal, goal)
        self.assertEqual(self.runtime.state.user_text, goal)
        self.assertEqual(self.runtime.state.voice, "off")
        self.assertFalse(self.runtime.job.done())
        self.runtime.executor.release.set()
        await self.runtime.job
        self.assertEqual(self.runtime.state.task, "succeeded")

    async def test_queued_text_does_not_overwrite_current_request(self):
        await self.runtime.submit_text("第一个目标")
        first_executor = self.runtime.executor
        first_job = self.runtime.job
        result = await self.runtime.submit_text("第二个目标")
        self.assertEqual(result["status"], "queued")
        self.assertEqual(self.runtime.state.user_text, "第一个目标")

        first_executor.release.set()
        await first_job
        await self.runtime.executor.started.wait()
        self.assertEqual(self.runtime.executor.goal, "第二个目标")
        self.assertEqual(self.runtime.state.user_text, "第二个目标")

    async def test_multiple_tasks_run_in_fifo_order(self):
        await self.runtime.submit_text("第一个目标")
        first_executor = self.runtime.executor
        first_job = self.runtime.job
        second = await self.runtime.submit_text("第二个目标")
        third = await self.runtime.submit_text("第三个目标")
        queued_snapshot = self.runtime.state.payload()
        self.assertEqual(queued_snapshot["task_goal"], "第一个目标")
        self.assertEqual([item["goal"] for item in queued_snapshot["task_queue"]],
                         ["第二个目标", "第三个目标"])
        self.assertEqual(self.events[-1]["type"], "task.queued")
        self.assertEqual(self.events[-1]["state"]["task_queue"], queued_snapshot["task_queue"])
        self.assertEqual((second["position"], third["position"]), (1, 2))

        first_executor.release.set()
        await first_job
        second_executor = self.runtime.executor
        second_job = self.runtime.job
        await second_executor.started.wait()
        self.assertEqual(second_executor.goal, "第二个目标")

        second_executor.release.set()
        await second_job
        third_executor = self.runtime.executor
        await third_executor.started.wait()
        self.assertEqual(third_executor.goal, "第三个目标")
        await self.runtime.cancel_task()

    async def test_cancel_current_preserves_queue_and_returns_original_task(self):
        first = await self.runtime.submit_text("第一个目标")
        first_executor = self.runtime.executor
        await first_executor.started.wait()
        await self.runtime.submit_text("第二个目标")
        third = await self.runtime.submit_text("第三个目标")

        queued_snapshot = self.runtime.state.payload()
        result = await self.runtime.handle_tool("cancel_task", {})
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["task_id"], first["task_id"])
        self.assertTrue(first_executor.stopped)
        second_executor, second_job = self.runtime.executor, self.runtime.job
        await second_executor.started.wait()
        self.assertEqual(second_executor.goal, "第二个目标")
        self.assertFalse(second_executor.stopped)
        self.assertEqual(self.runtime.state.task_goal, "第二个目标")
        self.assertEqual([item["goal"] for item in self.runtime.state.task_queue], ["第三个目标"])
        self.assertEqual(
            len(queued_snapshot["task_queue"]), 2
        )  # Published snapshots stay independent.
        self.assertEqual(self.runtime.last_result["status"], "running")
        self.assertEqual([item["task_id"] for item in self.runtime.execution_service.pending],
                         [third["task_id"]])

        second_executor.release.set()
        await second_job
        await self.runtime.executor.started.wait()
        self.assertEqual(self.runtime.executor.goal, "第三个目标")
        self.assertFalse(self.runtime.executor.stopped)
        self.assertEqual(self.runtime.state.task_queue, [])

    async def test_queue_waits_for_old_executor_interrupt_and_starts_only_once(self):
        first = await self.runtime.submit_text("第一个目标")
        first_executor, first_job = self.runtime.executor, self.runtime.job
        await first_executor.started.wait()
        await self.runtime.submit_text("第二个目标")
        await self.runtime.submit_text("第三个目标")
        interrupt_started, interrupt_release, terminal = (asyncio.Event() for _ in range(3))
        notify = self.runtime.execution_service.on_terminal

        async def delayed_interrupt():
            first_executor.stopped = True
            first_executor.release.set()
            interrupt_started.set()
            await interrupt_release.wait()

        async def notified(**params):
            await notify(**params)
            terminal.set()

        first_executor.cancel = delayed_interrupt
        self.runtime.execution_service.on_terminal = notified
        cancellation = asyncio.create_task(self.runtime.cancel_task())
        try:
            await asyncio.wait_for(interrupt_started.wait(), 1)
            await asyncio.wait_for(terminal.wait(), 1)
            # A has ended while interrupt() is still in flight. B must not
            # start on the shared runtime, and the caller must not cancel B.
            self.assertIs(self.runtime.executor, first_executor)
            self.assertFalse(first_job.done())
        finally:
            interrupt_release.set()
            result = await asyncio.wait_for(cancellation, 1)
        await self.runtime.executor.started.wait()
        self.assertEqual(result["task_id"], first["task_id"])
        self.assertEqual(self.runtime.executor.goal, "第二个目标")
        self.assertFalse(self.runtime.executor.stopped)
        self.assertEqual(len(self.runtime.execution_service.pending), 1)

    async def test_cancel_all_clears_queued_tasks(self):
        await self.runtime.submit_text("第一个目标")
        first_executor = self.runtime.executor
        await self.runtime.submit_text("不应执行的第二个目标")
        await self.runtime.submit_text("不应执行的第三个目标")

        result = await self.runtime.handle_tool("cancel_all_tasks", {})
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["cancelled_queued"], 2)
        self.assertTrue(first_executor.stopped)
        self.assertEqual(len(self.runtime.execution_service.pending), 0)
        self.assertEqual(self.runtime.state.task_queue, [])
        await asyncio.sleep(0)
        self.assertIs(self.runtime.executor, first_executor)

    async def test_shutdown_finalizes_queue_without_starting_it(self):
        first = await self.runtime.submit_text("第一个目标")
        first_executor = self.runtime.executor
        second = await self.runtime.submit_text("不应执行的第二个目标")
        service = self.runtime.execution_service
        service.on_terminal = AsyncMock()
        await service.close()
        self.assertIs(self.runtime.executor, first_executor)
        self.assertFalse(service.pending)
        self.assertTrue(first_executor.stopped)
        self.assertEqual({call.kwargs["task_id"] for call in service.on_terminal.await_args_list},
                         {first["task_id"], second["task_id"]})

    async def test_blank_text_does_not_create_executor(self):
        result = await self.runtime.submit_text("  \n ")
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(self.runtime.executor)

    async def test_blocked_is_not_reported_as_success(self):
        await self.start_job()
        async def blocked(*_args):
            return {"outcome": "blocked", "summary": "需要先登录"}
        await self.runtime.cancel_task()
        self.runtime.executor.run = blocked
        await self.runtime.run_job("打开应用")
        self.assertEqual(self.runtime.last_result["status"], "blocked")

    async def test_voice_shutdown_waits_for_resource_cleanup(self):
        cleanup_started = asyncio.Event()
        cleanup_finished = asyncio.Event()
        class ClosingVoice:
            async def stop(self):
                cleanup_started.set()
        async def session():
            await cleanup_started.wait()
            await asyncio.sleep(.05)
            cleanup_finished.set()
        self.runtime.interaction_service.voice = ClosingVoice()
        self.runtime.interaction_service.task = asyncio.create_task(session())
        await self.runtime.stop_voice()
        self.assertTrue(cleanup_finished.is_set())
        self.assertFalse(self.runtime.voice_task.cancelled())

    async def test_memory_tools_keep_voice_payload_small_and_use_exact_ids(self):
        memory = FakeMemory()
        self.use_memory_backend(memory)
        remembered = await self.runtime.handle_tool(
            "remember_memory", {"content": "  用户喜欢简洁回答  "}
        )
        self.assertEqual(remembered["status"], "succeeded")
        self.assertEqual(memory.calls[0][1][0]["content"], "用户喜欢简洁回答")
        self.assertEqual(memory.calls[0][1][0]["metadata"]["source"], "voice_explicit")

        recalled = await self.runtime.handle_tool("recall_memory", {"query": "用户喜欢怎样回答"})
        self.assertEqual(recalled["memories"][0]["id"], "memory-1")
        self.assertNotIn("metadata", recalled["memories"][0])
        self.assertNotIn("trace", recalled)

        forgotten = await self.runtime.handle_tool("forget_memory", {"memory_ids": ["memory-1"]})
        self.assertEqual(forgotten["status"], "succeeded")
        self.assertEqual(memory.calls[-1], ("forget", ["memory-1"]))

    async def test_memory_tools_fail_closed_without_service_or_valid_text(self):
        unavailable = await self.runtime.handle_tool("recall_memory", {"query": "偏好"})
        self.assertEqual(unavailable["status"], "failed")
        self.use_memory_backend(FakeMemory())
        invalid = await self.runtime.handle_tool("remember_memory", {"content": "  "})
        self.assertEqual(invalid["status"], "failed")
        unobserved = await self.runtime.handle_tool("forget_memory", {"memory_ids": ["memory-1"]})
        self.assertEqual(unobserved["status"], "failed")
        self.assertIn("删除前必须先检索", unobserved["message"])

    async def test_curate_memory_routes_sources_without_creating_a_desktop_task(self) -> None:
        self.use_memory_backend(FakeMemory())
        memory = AsyncMock(return_value={"status": "accepted", "job_id": "job"})
        execution = AsyncMock()
        self.runtime.memory.curate_memory = memory
        self.runtime.execution_service.start = execution
        interaction = SimpleNamespace(
            session=SimpleNamespace(session_id="session"),
            interaction_id="turn",
            user_event=SimpleNamespace(event_id="event"),
        )
        outcome = await self.runtime.handle_tool(
            "curate_memory", {"instruction": "歌名是锡林河"}, interaction=interaction,
        )
        assert outcome == {"status": "accepted", "job_id": "job"}
        memory.assert_awaited_once_with(
            "歌名是锡林河", session_id="session", interaction_id="turn", source_event_id="event",
        )
        execution.assert_not_awaited()

    async def test_dashboard_snapshot_and_confirmed_exact_delete_use_memory_service(self):
        memory = FakeMemory()
        self.use_memory_backend(memory)
        snapshot = await self.runtime.memory_snapshot(query="简洁", selected_id="memory-1",
                                                      node_limit=20, edge_limit=30)
        self.assertEqual(snapshot["nodes"][0]["id"], "memory-1")
        self.assertEqual(memory.calls[-1], ("inspect", "简洁", "memory-1", 20, 30))
        deleted = await self.runtime.delete_memory_node("memory-1")
        self.assertEqual(deleted["status"], "succeeded")
        self.assertEqual(memory.calls[-1], ("forget", ["memory-1"]))

    async def test_runtime_close_closes_memory_worker(self):
        memory = FakeMemory()
        self.use_memory_backend(memory)
        await self.runtime.close()
        self.assertTrue(memory.closed)

    async def test_skill_tools_use_original_turn_and_enforce_confirmation(self):
        authoring = FakeSkillAuthoring()
        self.runtime.skill_authoring = authoring
        interaction = SimpleNamespace(
            interaction_id="int_one",
            session=SimpleNamespace(session_id="ses_one"),
            user_event=SimpleNamespace(content="把刚才流程沉淀成 Skill"))

        found = await self.runtime.handle_tool(
            "find_skill", {"query": "music", "limit": 3},
            interaction=interaction)
        accepted = await self.runtime.handle_tool(
            "prepare_skill", {"request": "被模型改写的请求"},
            interaction=interaction)
        installed = await self.runtime.handle_tool(
            "install_skill_draft", {"draft_id": "skd_0123456789abcdef"},
            interaction=interaction)

        self.assertEqual(found["skills"][0]["limit"], 3)
        self.assertEqual(accepted["status"], "accepted")
        self.assertEqual(authoring.prepared[0][0], "把刚才流程沉淀成 Skill")
        if self.runtime.skill_jobs:
            await asyncio.gather(*self.runtime.skill_jobs)
        self.assertEqual(installed["status"], "installed")
        self.assertEqual(authoring.installed,
                         [("skd_0123456789abcdef", "ses_one")])

        interaction.user_event.content = "这个草稿具体写了什么？"
        denied = await self.runtime.handle_tool(
            "install_skill_draft", {"draft_id": "skd_0123456789abcdef"},
            interaction=interaction)
        self.assertEqual(denied["status"], "confirmation_required")


class FakeAudio:
    def __init__(self):
        self.cleared = False
        self.chunks = []

    def clear(self):
        self.cleared = True

    def append(self, data):
        self.chunks.append(data)


class FakeSocket:
    def __init__(self):
        self.sent = []

    async def send(self, message):
        self.sent.append(message)


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_end_voice_tool_is_only_advertised_with_microphone(self) -> None:
        for microphone in (False, True):
            with self.subTest(microphone=microphone):
                voice = QwenRealtimeSession(
                    AsyncMock(), lambda *_a, **_kw: None, microphone=microphone)
                socket = FakeSocket()
                voice.ws = socket
                await voice.send_session_update({})
                tools = json.loads(socket.sent[0])["session"]["tools"]
                self.assertEqual(
                    any(item["function"]["name"] == "end_voice_session" for item in tools),
                    microphone,
                )

    async def test_end_voice_acknowledges_current_user_call_without_extra_reply(self) -> None:
        handler = AsyncMock(return_value={"status": "accepted"})
        socket = FakeSocket()
        end_requests: list[dict[str, object]] = []

        async def on_event(kind: str, payload: dict[str, object]) -> None:
            if kind == "voice_end_requested":
                self.assertEqual(
                    json.loads(socket.sent[-1])["item"]["type"], "function_call_output")
                end_requests.append(payload)

        voice = QwenRealtimeSession(
            handler, lambda *_a, **_kw: None, microphone=True,
            host_turn_control=True, conversation_event=on_event,
        )
        voice.ws = socket
        voice.response_origins.append({"kind": "notification", "notification_id": "notice"})
        await voice.receive({"type": "response.created", "response": {"id": "notification"}})
        event = {
            "type": "response.function_call_arguments.done",
            "call_id": "stop",
            "name": "end_voice_session",
            "arguments": "{}",
        }
        await voice.receive({**event, "response_id": "notification"})
        handler.assert_not_awaited()

        voice.current_query_id = "query"
        voice.response_origins.append({"kind": "user", "query_id": "query"})
        await voice.receive({"type": "response.created", "response": {"id": "user"}})
        await voice.receive({**event, "response_id": "user"})
        await asyncio.gather(*voice.deliveries)
        handler.assert_awaited_once_with(
            "end_voice_session", "{}", {"response_id": "user", "call_id": "stop"},
        )
        self.assertEqual(
            [json.loads(message)["item"]["type"] for message in socket.sent],
            ["function_call_output"],
        )
        self.assertEqual(end_requests, [{"response_id": "user"}])
        self.assertTrue(voice.results.empty(), "no ordinary tool-result response is queued")

    async def test_farewell_waits_for_provider_and_local_playback(self) -> None:
        voice = QwenRealtimeSession(lambda *_args: None, lambda *_args, **_kw: None)
        socket = FakeSocket()
        voice.ws = socket
        farewell = asyncio.create_task(voice.say_farewell())
        try:
            await asyncio.sleep(0)
            self.assertEqual(json.loads(socket.sent[-1])["type"], "response.create")
            await voice.receive({"type": "response.created", "response": {"id": "farewell-1"}})
            voice.playback_changed(True)
            await voice.receive({"type": "response.done", "response": {"id": "farewell-1"}})
            self.assertTrue(voice.playback_pending)
            self.assertFalse(farewell.done())
            voice.playback_changed(False)
            await asyncio.wait_for(farewell, 1)
        finally:
            farewell.cancel()
            await asyncio.gather(farewell, return_exceptions=True)

    async def test_audio_done_finishes_current_playback_without_stale_response_interference(self):
        voice = QwenRealtimeSession(lambda *_args: None, lambda *_args, **_kw: None)
        audio = Mock()
        voice.audio = audio
        voice.response_id = "current"
        voice._schedule_response_finalizer = Mock()
        await voice.receive({"type": "response.audio.done", "response_id": "old"})
        audio.finish.assert_not_called()
        await voice.receive({"type": "response.audio.done", "response_id": "current"})
        audio.finish.assert_called_once()

    def test_voice_exposes_explicit_memory_tools_and_deletion_guardrail(self):
        names = {item["function"]["name"] for item in TOOLS}
        self.assertTrue({"remember_memory", "recall_memory", "forget_memory"} <= names)
        curate = next(
            tool["function"] for tool in TOOLS if tool["function"]["name"] == "curate_memory"
        )
        self.assertEqual(curate["parameters"]["required"], ["instruction"])
        self.assertTrue({"find_skill", "prepare_skill", "install_skill_draft"} <= names)
        self.assertIn("只有用户明确说要记住", INSTRUCTIONS)
        self.assertIn("匹配不唯一时先确认", INSTRUCTIONS)
        self.assertIn("必须在同一个 response 中实际调用 run_task", INSTRUCTIONS)
        self.assertIn("先调用 find_skill 避免重复", INSTRUCTIONS)

    async def test_barge_in_clears_audio_without_cancelling_task(self):
        calls = []
        voice = QwenRealtimeSession(lambda *args: calls.append(args), lambda *_args, **_kw: None)
        voice.audio, voice.ws = FakeAudio(), FakeSocket()
        voice.response_id, voice.response_active = "old", True
        await voice.receive({"type": "input_audio_buffer.speech_started"})
        await voice.receive(
            {"type": "response.audio.delta", "response_id": "old", "delta": "old audio"}
        )
        self.assertTrue(voice.audio.cleared)
        self.assertFalse(voice.audio.chunks)
        self.assertFalse(calls)

    async def test_first_user_turn_does_not_interrupt_idle_audio_device(self):
        voice = QwenRealtimeSession(
            lambda *_args: None, lambda *_args, **_kw: None)
        voice.audio, voice.ws = FakeAudio(), FakeSocket()

        await voice.receive({"type": "input_audio_buffer.speech_started"})

        self.assertFalse(voice.audio.cleared)
        self.assertTrue(voice.input_turn_pending)

    async def test_finish_pending_input_waits_for_user_response(self):
        voice = QwenRealtimeSession(
            lambda *_args: None, lambda *_args, **_kw: None)
        voice.audio, voice.ws = FakeAudio(), FakeSocket()
        await voice.receive({"type": "input_audio_buffer.speech_started"})

        waiter = asyncio.create_task(voice.finish_pending_input(timeout=.2))
        await asyncio.sleep(0)
        self.assertFalse(waiter.done())
        await voice.receive({"type": "response.created", "response": {"id": "r1"}})
        await voice.receive({"type": "response.done", "response": {"id": "r1"}})

        self.assertTrue(await waiter)

    async def test_input_transcription_delta_is_streamed_but_only_final_is_recorded(self):
        emitted, recorded = [], []

        async def conversation_event(kind, payload):
            recorded.append((kind, payload))

        voice = QwenRealtimeSession(
            lambda *_args: None,
            lambda kind, **payload: emitted.append((kind, payload)),
            conversation_event=conversation_event)
        voice.audio, voice.ws = FakeAudio(), FakeSocket()

        await voice.receive({"type": "input_audio_buffer.speech_started"})
        await voice.receive({
            "type": "conversation.item.input_audio_transcription.delta",
            "text": "打开音乐", "stash": "播放",
        })

        self.assertIn(("voice.user_text_delta", {"user_text": "打开音乐播放"}), emitted)
        self.assertEqual(recorded, [("user_speech_started", {})])

        await voice.receive({"type": "input_audio_buffer.speech_stopped"})
        await voice.receive({
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "item-1", "transcript": "打开音乐播放一首歌",
        })

        self.assertIn(("voice.user_text", {"user_text": "打开音乐播放一首歌"}), emitted)
        self.assertEqual(recorded, [
            ("user_speech_started", {}),
            ("user_speech_stopped", {}),
            ("user_final", {"transcript": "打开音乐播放一首歌", "item_id": "item-1"}),
        ])

    async def test_session_policy_history_current_query_and_response_are_ordered(self):
        from boxagent.agent.runtime.models import RuntimeMessage

        voice = QwenRealtimeSession(
            lambda *_args: None, lambda *_args, **_kw: None,
            instructions="STABLE POLICY + SOUL",
            environment_context=lambda: "[BoxAgent可信运行环境]\n时区：Asia/Shanghai",
            conversation_history=(
                RuntimeMessage("user", "我偏好简洁回答", sequence=2),
                RuntimeMessage("assistant", "好的", sequence=3),
            ))
        voice.ws = FakeSocket()

        await voice.configure_session({"voice": "test"})
        voice.ready.set()
        await voice.submit_text("现在打开音乐")

        sent = [json.loads(item) for item in voice.ws.sent]
        self.assertEqual(sent[0]["type"], "session.update")
        self.assertEqual(sent[0]["session"]["instructions"], "STABLE POLICY + SOUL")
        self.assertEqual(sent[1:3], [
            {"type": "conversation.item.create", "item": {
                "type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "我偏好简洁回答"}]}},
            {"type": "conversation.item.create", "item": {
                "type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": "好的"}]}},
        ])
        self.assertEqual(sent[3], {"type": "conversation.item.create", "item": {
            "type": "message", "role": "system",
            "content": [{"type": "input_text",
                         "text": "[BoxAgent可信运行环境]\n时区：Asia/Shanghai"}]}})
        self.assertEqual(sent[4], {"type": "conversation.item.create", "item": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": "现在打开音乐"}]}})
        self.assertEqual(sent[5]["type"], "response.create")

    async def test_qwen_trace_records_actual_non_audio_wire_requests(self):
        traces = []
        voice = QwenRealtimeSession(
            lambda *_args: None, lambda *_args, **_kw: None,
            product_session_id="ses-1",
            trace=lambda kind, **payload: traces.append((kind, payload)))
        voice.ws = FakeSocket()
        voice.ready.set()

        await voice.submit_text("检查上下文")

        requests = [payload for kind, payload in traces
                    if kind == "client.request"]
        self.assertEqual(requests[0]["product_session_id"], "ses-1")
        self.assertEqual(requests[0]["request"]["item"]["role"], "user")
        self.assertEqual(requests[1]["request"]["type"], "response.create")

    async def test_checkpoint_is_injected_before_native_history(self):
        from boxagent.agent.runtime.models import RuntimeMessage

        voice = QwenRealtimeSession(
            lambda *_args: None, lambda *_args, **_kw: None,
            conversation_checkpoint="<boxagent_context_checkpoint>{}</boxagent_context_checkpoint>",
            conversation_history=(RuntimeMessage("user", "最近消息", sequence=5),))
        voice.ws = FakeSocket()

        await voice.configure_session({"voice": "test"})

        sent = [json.loads(item) for item in voice.ws.sent]
        self.assertEqual(sent[1]["item"]["role"], "system")
        self.assertIn("boxagent_context_checkpoint",
                      sent[1]["item"]["content"][0]["text"])
        self.assertEqual(sent[2]["item"]["role"], "user")

    async def test_stable_memory_profile_is_injected_before_checkpoint(self):
        voice = QwenRealtimeSession(
            lambda *_args: None, lambda *_args, **_kw: None,
            stable_memory_context="<boxagent_stable_profile>{}</boxagent_stable_profile>",
            conversation_checkpoint="<boxagent_context_checkpoint>{}</boxagent_context_checkpoint>")
        voice.ws = FakeSocket()

        await voice.configure_session({"voice": "test"})

        sent = [json.loads(item) for item in voice.ws.sent]
        self.assertIn("stable_profile", sent[1]["item"]["content"][0]["text"])
        self.assertIn("context_checkpoint", sent[2]["item"]["content"][0]["text"])

    async def test_voice_turn_injects_fresh_environment_when_speech_starts(self):
        snapshots = iter(("env-one", "env-two"))
        voice = QwenRealtimeSession(
            lambda *_args: None, lambda *_args, **_kw: None,
            environment_context=lambda: next(snapshots))
        voice.audio, voice.ws = FakeAudio(), FakeSocket()

        await voice.receive({"type": "input_audio_buffer.speech_started"})
        await voice.receive({"type": "input_audio_buffer.speech_stopped"})
        await voice.receive({"type": "input_audio_buffer.speech_started"})

        sent = [json.loads(item) for item in voice.ws.sent]
        self.assertEqual([
            item["item"]["content"][0]["text"] for item in sent
        ], ["env-one", "env-two"])
        self.assertTrue(all(item["item"]["role"] == "system" for item in sent))

    async def test_environment_capture_failure_does_not_block_text_turn(self):
        traces = []

        def failed_environment():
            raise RuntimeError("clock unavailable")

        voice = QwenRealtimeSession(
            lambda *_args: None, lambda *_args, **_kw: None,
            environment_context=failed_environment,
            trace=lambda kind, **payload: traces.append((kind, payload)))
        voice.ws = FakeSocket()
        voice.ready.set()
        await voice.submit_text("继续聊天")

        sent = [json.loads(item) for item in voice.ws.sent]
        self.assertEqual(sent[0]["item"]["role"], "user")
        self.assertEqual(sent[1]["type"], "response.create")
        self.assertEqual(traces[0][0], "environment.capture_failed")

    async def test_cancelled_response_does_not_publish_assistant_final(self):
        records = []

        async def record(kind, payload):
            records.append((kind, payload))

        voice = QwenRealtimeSession(lambda *_args: None, lambda *_args, **_kw: None,
                          conversation_event=record)
        voice.audio, voice.ws = FakeAudio(), FakeSocket()
        await voice.receive({"type": "response.created", "response": {"id": "old"}})
        await voice.receive({"type": "response.audio_transcript.done",
                             "response_id": "old", "transcript": "尚未送达的回答"})
        await voice.receive({"type": "input_audio_buffer.speech_started"})
        await voice.receive({"type": "response.done", "response": {"id": "old"}})

        self.assertNotIn("assistant_final", [kind for kind, _payload in records])
        done = next(payload for kind, payload in records if kind == "response_done")
        self.assertTrue(done["cancelled"])

    async def test_execution_promise_without_tool_call_is_repaired_by_host(self):
        calls = []
        records = []

        async def handle_tool(name, arguments, metadata):
            calls.append((name, arguments, metadata))
            return {"status": "accepted", "task_id": "task-1"}

        async def record(kind, payload):
            records.append((kind, payload))

        voice = QwenRealtimeSession(
            handle_tool, lambda *_args, **_kw: None,
            conversation_event=record, delegation_review=AsyncMock(return_value=True))
        await voice.receive({"type": "response.created", "response": {"id": "r1"}})
        await voice.receive({
            "type": "response.audio_transcript.done",
            "response_id": "r1",
            "transcript": "我开始处理啦，你可以继续聊天。",
        })
        await voice.receive({"type": "response.done", "response": {"id": "r1"}})
        await asyncio.gather(*tuple(voice.deliveries))

        self.assertEqual(calls, [(
            "run_task", "{}",
            {"response_id": "r1", "call_id": "implicit-run-task:r1"})])
        done = next(payload for kind, payload in records if kind == "response_done")
        self.assertFalse(done["has_tool_calls"])
        self.assertTrue(done["delegation_review_pending"])

    async def test_retry_promise_without_tool_call_is_repaired_by_host(self):
        calls = []

        async def handle_tool(name, arguments, metadata):
            calls.append((name, arguments, metadata))
            return {"status": "accepted", "task_id": "task-retry"}

        voice = QwenRealtimeSession(
            handle_tool, lambda *_args, **_kw: None, delegation_review=AsyncMock(return_value=True))
        await voice.receive({"type": "response.created",
                             "response": {"id": "retry-1"}})
        await voice.receive({
            "type": "response.audio_transcript.done",
            "response_id": "retry-1",
            "transcript": "我再试一次，你先不用管",
        })
        await voice.receive({"type": "response.done",
                             "response": {"id": "retry-1"}})
        await asyncio.gather(*tuple(voice.deliveries))

        self.assertEqual(calls, [(
            "run_task", "{}",
            {"response_id": "retry-1",
             "call_id": "implicit-run-task:retry-1"})])

    async def test_queued_implicit_task_is_not_reported_as_error(self):
        emitted = []

        async def handle_tool(*_args):
            return {"status": "queued", "task_id": "task-queued", "position": 1}

        voice = QwenRealtimeSession(
            handle_tool,
            lambda kind, **payload: emitted.append((kind, payload)),
            delegation_review=AsyncMock(return_value=True),
        )
        await voice.run_implicit_delegation("r-queued", "我继续处理")

        self.assertNotIn("voice.error", [kind for kind, _payload in emitted])

    async def test_negative_or_meta_response_does_not_trigger_implicit_task(self):
        calls = []
        voice = QwenRealtimeSession(
            lambda *args: calls.append(args), lambda *_args, **_kw: None,
            delegation_review=AsyncMock(return_value=False))
        for response_id, transcript in (
                ("r1", "我还没开始处理，需要你先确认。"),
                ("r2", "如果你愿意，我可以开始处理。"),
                ("r3", "微信恢复正常后，你可以再试一次。"),
                ("r4", "我是赫萝。Leon，你今天想让我帮你处理点什么？"),
                ("r5", "我这就把原因告诉你。"),
                ("r6", "当然可以，后台正在处理计算器的操作，你随时可以继续和我聊。"),
                ("r7", "任务已经开始处理了，你可以继续聊天。"),
                ("r8", "我正在处理刚才的任务，你说就好。"),
                ("r9", "正在帮你打开计算器。"),
                ("r10", "我正在帮你播放音乐。"),
                ("r11", "我现在还在帮你打开计算器。"),
                ("r12", "已经帮你打开计算器了。")):
            await voice.receive({"type": "response.created",
                                 "response": {"id": response_id}})
            await voice.receive({"type": "response.text.done",
                                 "response_id": response_id,
                                 "text": transcript})
            await voice.receive({"type": "response.done",
                                 "response": {"id": response_id}})

        self.assertEqual(calls, [])

    async def test_transport_obeys_semantic_review_instead_of_phrase_matching(self):
        for approved in (False, True):
            with self.subTest(approved=approved):
                handler = AsyncMock(return_value={"status": "accepted"})
                reviewer = AsyncMock(return_value=approved)
                voice = QwenRealtimeSession(handler, lambda *_args, **_kw: None,
                                            delegation_review=reviewer)
                await voice.receive({"type": "response.created", "response": {"id": "reply"}})
                await voice.receive({"type": "response.text.done", "response_id": "reply",
                                     "text": "I'll take care of it now."})
                await voice.receive({"type": "response.done", "response": {"id": "reply"}})
                await asyncio.gather(*tuple(voice.deliveries))
                reviewer.assert_awaited_once_with("reply", "I'll take care of it now.")
                self.assertEqual(handler.await_count, int(approved))

    async def test_interleaved_responses_do_not_share_transcript_fallback(self):
        calls = []
        async def tool(*args):
            calls.append(args)
            return {"status": "accepted"}
        voice = QwenRealtimeSession(tool, lambda *_args, **_kw: None,
                                    delegation_review=AsyncMock(return_value=True))
        await voice.receive({"type": "response.created", "response": {"id": "empty"}})
        await voice.receive({"type": "response.created", "response": {"id": "promise"}})
        await voice.receive(
            {
                "type": "response.text.delta",
                "response_id": "promise",
                "delta": "我这就去打开计算器。",
            }
        )
        await voice.receive({"type": "response.done", "response": {"id": "empty"}})
        await asyncio.sleep(0)
        self.assertEqual(calls, [])
        await voice.receive({"type": "response.done", "response": {"id": "promise"}})
        await asyncio.gather(*tuple(voice.deliveries))
        self.assertEqual(len(calls), 1)

    async def test_response_output_recovers_missing_incremental_function_call(self):
        calls = []

        async def handle_tool(name, arguments, metadata):
            calls.append((name, arguments, metadata))
            return {"status": "accepted"}

        voice = QwenRealtimeSession(handle_tool, lambda *_args, **_kw: None)
        await voice.receive({"type": "response.created", "response": {"id": "r1"}})
        await voice.receive({"type": "response.done", "response": {
            "id": "r1",
            "output": [{
                "type": "function_call", "call_id": "call-1",
                "name": "run_task", "arguments": "{}",
            }],
        }})
        await asyncio.gather(*tuple(voice.deliveries))

        self.assertEqual(calls, [(
            "run_task", "{}", {"response_id": "r1", "call_id": "call-1"})])

    async def test_function_call_starts_before_response_done_and_is_not_repeated(self):
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def handle_tool(name, arguments, metadata):
            calls.append((name, arguments, metadata))
            started.set()
            await release.wait()
            return {"status": "accepted"}

        voice = QwenRealtimeSession(handle_tool, lambda *_args, **_kw: None)
        await voice.receive({"type": "response.created", "response": {"id": "r1"}})
        await voice.receive({
            "type": "response.function_call_arguments.done",
            "response_id": "r1", "call_id": "call-1",
            "name": "run_task", "arguments": "{}",
        })

        await asyncio.wait_for(started.wait(), timeout=.2)
        self.assertTrue(voice.response_active)
        self.assertEqual(len(calls), 1)

        await voice.receive({"type": "response.done", "response": {
            "id": "r1",
            "output": [{
                "type": "function_call", "call_id": "call-1",
                "name": "run_task", "arguments": "{}",
            }],
        }})
        self.assertEqual(len(calls), 1)

        release.set()
        await asyncio.gather(*tuple(voice.deliveries))

    async def test_late_provider_call_does_not_repeat_a_repaired_delegation(self):
        calls = []
        async def tool(*args):
            calls.append(args)
            return {"status": "accepted"}
        voice = QwenRealtimeSession(tool, lambda *_args, **_kw: None)
        await voice.receive({"type": "response.created", "response": {"id": "r1"}})
        await voice.receive({"type": "response.text.done", "response_id": "r1",
                             "text": "我这就去打开科学计算器。"})
        await voice._finalize_response("r1", source="audio_done")
        await asyncio.gather(*tuple(voice.deliveries))
        await voice.receive({"type": "response.function_call_arguments.done", "response_id": "r1",
                             "call_id": "late-call", "name": "run_task", "arguments": "{}"})
        await asyncio.sleep(0)
        self.assertEqual(len(calls), 1)

    async def test_audio_done_closes_response_when_provider_done_is_missing(self):
        records = []

        async def record(kind, payload):
            records.append((kind, payload))

        voice = QwenRealtimeSession(
            lambda *_args: None, lambda *_args, **_kw: None,
            conversation_event=record)
        voice.input_turn_pending = True
        voice.input_turn_settled.clear()
        await voice.receive({"type": "response.created", "response": {"id": "r1"}})
        await voice.receive({
            "type": "response.audio_transcript.done",
            "response_id": "r1", "transcript": "已经处理。",
        })
        await voice.receive({"type": "response.audio.done", "response_id": "r1"})

        await asyncio.wait_for(voice.input_turn_settled.wait(), timeout=1)
        self.assertFalse(voice.response_active)
        self.assertEqual(
            [kind for kind, _payload in records],
            ["response_created", "assistant_final", "response_done"])

        await voice.receive({"type": "response.done", "response": {"id": "r1"}})
        self.assertEqual(
            [kind for kind, _payload in records].count("response_done"), 1)

    async def test_result_waits_until_user_and_response_finish(self):
        voice = QwenRealtimeSession(None, lambda *_args, **_kw: None)
        voice.ws = FakeSocket()
        voice.user_speaking = True
        await voice.results.put((
            "real-call", "remember_memory", {"status": "succeeded"}))
        worker = asyncio.create_task(voice.deliver_results())
        await asyncio.sleep(.15)
        self.assertEqual(len(voice.ws.sent), 1)  # Acknowledge before speaking.
        self.assertEqual(json.loads(voice.ws.sent[0])["item"]["type"], "function_call_output")
        voice.user_speaking = False
        await asyncio.sleep(.15)
        self.assertEqual(len(voice.ws.sent), 2)
        self.assertEqual(list(voice.response_origins),
                         [{"kind": "tool_result", "call_id": "real-call", "memory_speech": True}])
        self.assertIn("queued", json.loads(voice.ws.sent[-1])["response"]["instructions"])
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

    async def test_accepted_background_task_does_not_create_duplicate_followup(self):
        traces = []
        voice = QwenRealtimeSession(
            None, lambda *_args, **_kw: None,
            trace=lambda event, **payload: traces.append((event, payload)))
        voice.ws = FakeSocket()
        await voice.results.put((
            "run-call", "run_task",
            {"status": "accepted", "task_id": "task-1"}))

        worker = asyncio.create_task(voice.deliver_results())
        await asyncio.sleep(.05)
        sent = [json.loads(message) for message in voice.ws.sent]
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["type"], "conversation.item.create")
        self.assertEqual(sent[0]["item"]["type"], "function_call_output")
        self.assertEqual(list(voice.response_origins), [])
        self.assertIn("tool.followup_suppressed",
                      [event for event, _payload in traces])

    async def test_accepted_curation_acks_without_requesting_another_response(self) -> None:
        voice = QwenRealtimeSession(None, lambda *_args, **_kw: None)
        voice.ws = FakeSocket()
        await voice.results.put(("call", "curate_memory", {"status": "accepted", "job_id": "job"}))
        delivery = asyncio.create_task(voice.deliver_results())
        try:
            async with asyncio.timeout(1):
                while not voice.ws.sent:
                    await asyncio.sleep(.001)
            assert [json.loads(message)["type"] for message in voice.ws.sent] == [
                "conversation.item.create",
            ]
            assert not voice.response_origins
        finally:
            delivery.cancel()
            await asyncio.gather(delivery, return_exceptions=True)

    async def test_failed_background_task_still_gets_a_spoken_followup(self):
        voice = QwenRealtimeSession(None, lambda *_args, **_kw: None)
        voice.ws = FakeSocket()
        await voice.results.put((
            "run-call", "run_task",
            {"status": "failed", "message": "任务未启动"}))

        worker = asyncio.create_task(voice.deliver_results())
        await asyncio.sleep(.05)
        sent = [json.loads(message) for message in voice.ws.sent]
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

        self.assertEqual([item["type"] for item in sent], [
            "conversation.item.create", "response.create"])

    async def test_notification_is_an_immediate_synthetic_user_turn(self):
        voice = QwenRealtimeSession(None, lambda *_args, **_kw: None)
        voice.ws = FakeSocket()
        item = {"notification_id": "notice-1", "outcome": "succeeded",
                "summary": "计算器结果是 42"}
        await voice.notify_task_result(item)

        worker = asyncio.create_task(voice.deliver_notifications())
        await asyncio.sleep(.05)
        sent = [json.loads(message) for message in voice.ws.sent]
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

        self.assertEqual(sent[0]["type"], "conversation.item.create")
        self.assertEqual(sent[0]["item"]["role"], "user")
        self.assertIn("计算器结果是 42", sent[0]["item"]["content"][0]["text"])
        self.assertEqual(sent[1]["type"], "response.create")
        self.assertEqual(list(voice.response_origins), [{
            "kind": "notification", "notification_id": "notice-1", "notification_item": item}])

    async def test_notification_transcript_does_not_overwrite_visible_chat(self):
        emitted = []
        voice = QwenRealtimeSession(
            None, lambda kind, **payload: emitted.append((kind, payload)))
        voice.response_origins.append(
            {"kind": "notification", "notification_id": "notice-1"})

        await voice.receive({"type": "response.created",
                             "response": {"id": "notification-r"}})
        await voice.receive({"type": "response.audio_transcript.delta",
                             "response_id": "notification-r",
                             "delta": "计算器已完成"})
        await voice.receive({"type": "response.audio_transcript.done",
                             "response_id": "notification-r",
                             "transcript": "计算器已完成。"})

        self.assertNotIn("voice.assistant_text",
                         [kind for kind, _payload in emitted])
        self.assertEqual(
            voice.response_transcripts["notification-r"], "计算器已完成。")

    async def test_idle_timeout_error_is_not_shown_to_user(self):
        events = []
        voice = QwenRealtimeSession(None, lambda kind, **data: events.append(
            {"type": kind, **data}))
        voice.ready.set()

        await voice.receive({
            "type": "error",
            "error": {"message": (
                "Your session was closed because no user input was received "
                "for 180 seconds.")},
        })

        self.assertEqual(events, [])

        await voice.receive({
            "type": "error",
            "error": {
                "code": "response_idle_timeout",
                "message": (
                    "Your session was closed because no response was generated "
                    "for 180 seconds."),
            },
        })

        self.assertEqual(events, [])

    async def test_tool_result_response_is_marked_separately_from_user_response(self):
        records = []

        async def record(kind, payload):
            records.append((kind, payload))

        voice = QwenRealtimeSession(lambda *_args: None, lambda *_args, **_kw: None,
                          conversation_event=record)
        voice.response_origins.append(
            {"kind": "tool_result", "call_id": "call-1"})
        await voice.receive({"type": "response.created", "response": {"id": "result-r"}})

        payload = next(payload for kind, payload in records
                       if kind == "response_created")
        self.assertEqual(payload["origin"], "tool_result")
        self.assertEqual(payload["call_id"], "call-1")

    async def test_multiple_requested_responses_keep_their_origins_in_order(self):
        records = []

        async def record(kind, payload):
            records.append((kind, payload))

        voice = QwenRealtimeSession(lambda *_args: None, lambda *_args, **_kw: None,
                          conversation_event=record)
        voice.response_origins.extend([
            {"kind": "tool_result", "call_id": "call-1"},
            {"kind": "user"},
        ])

        await voice.receive({"type": "response.created", "response": {"id": "tool-r"}})
        await voice.receive({"type": "response.created", "response": {"id": "user-r"}})

        created = [payload for kind, payload in records
                   if kind == "response_created"]
        self.assertEqual(created[0]["origin"], "tool_result")
        self.assertEqual(created[0]["call_id"], "call-1")
        self.assertEqual(created[1]["origin"], "user")


if __name__ == "__main__":
    unittest.main()
