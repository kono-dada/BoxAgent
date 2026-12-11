"""Engine IPC boundary and lifecycle tests."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from boxagent.application.event_runs import EventRuns, ExternalEventIntegration
from boxagent.core.states import Snapshot
from boxagent.entrypoints import engine
from boxagent.interfaces.engine.client import EngineClient, EngineDisconnected
from boxagent.interfaces.engine.server import EngineServer
from boxagent.interfaces.engine.supervisor import EngineSupervisor


class EngineEntrypointTests(unittest.TestCase):
    def test_cli_uses_configured_provider_unless_explicitly_overridden(self) -> None:
        server = Mock(run=AsyncMock())
        cases = (
            ("deepseek", [], "deepseek"),
            ("codex", [], "codex"),
            ("deepseek", ["--task-provider", "codex"], "codex"),
            ("codex", ["--task-provider", "deepseek"], "deepseek"),
        )
        for configured, flags, expected in cases:
            settings = SimpleNamespace(task_provider=configured, log_dir=Path("logs"))
            with (
                self.subTest(configured=configured, flags=flags),
                patch("sys.argv", ["engine", "--socket", "engine.sock", *flags]),
                patch("boxagent.bootstrap.settings.load_settings", return_value=settings),
                patch("boxagent.bootstrap.engine.create_engine_server", return_value=server)
                as create_server,
                patch.object(engine, "configure_logging"),
                patch.object(engine, "install_asyncio_handler"),
                patch.object(engine, "shutdown_logging"),
            ):
                engine.main()
                self.assertEqual(create_server.call_args.kwargs["task_provider"], expected)


class FakeApplication:
    def __init__(self, publish):
        self.publish = publish
        self.state = Snapshot()
        self.external_events: ExternalEventIntegration | None = None
        self.last_result = {"status": "idle"}
        self.closed = False

    async def start(self):
        pass

    async def toggle_context(self):
        self.state.context_enabled = not self.state.context_enabled
        self.state.revision += 1
        self.publish({"type": "context.updated", "state": self.state.payload()})

    async def toggle_voice(self):
        self.state.voice = "ready" if self.state.voice == "off" else "off"
        return None

    def set_game_companion_mode(self, enabled: bool) -> dict[str, object]:
        self.state.game_companion_enabled = enabled
        return {"status": "succeeded", "enabled": enabled}

    async def submit_text(self, goal):
        return {"status": "accepted", "goal": goal}

    async def list_sessions(self, *, include_archived=False):
        return [{"session_id": "ses_1", "archived": include_archived}]

    async def create_session(self, title="新会话"):
        return {"session_id": "ses_new", "title": title}

    async def activate_session(self, session_id):
        return {"session_id": session_id}

    async def archive_session(self, session_id):
        return {"session_id": session_id, "archived": True}

    async def session_events(self, session_id, *, after_sequence=0, limit=None):
        return [{"session_id": session_id, "sequence": after_sequence + 1,
                 "limit": limit}]

    async def cancel_task(self):
        self.last_result = {"status": "running", "task_id": "next"}
        return {"status": "cancelled", "task_id": "current"}

    async def cancel_all_tasks(self):
        self.last_result = {"status": "cancelled"}
        return {"status": "cancelled", "cancelled_queued": 2}

    async def answer_approval(self, allowed):
        self.state.approval = "" if allowed else "denied"

    async def remember_memory(self, content, *, source="explicit"):
        return {"status": "succeeded", "content": content, "source": source}

    async def recall_memory(self, query, *, top_k=5):
        return {"query": query, "top_k": top_k}

    async def forget_memory(self, memory_ids):
        return {"status": "succeeded", "memory_ids": memory_ids}

    async def memory_snapshot(self, **arguments):
        return {"arguments": arguments, "nodes": [], "edges": []}

    def memory_activation(self):
        return {"activation_id": "mact_fixture", "query": "test", "nodes": [], "edges": []}

    async def context_snapshot(self, session_id=""):
        # Large enough to exceed asyncio's default 64 KiB stream line limit.
        return {"status": "ready", "session_id": session_id,
                "entries": [{"seq": index, "preview": "上" * 160}
                            for index in range(400)]}

    async def context_entry(self, session_id, seq):
        return {"status": "ready", "seq": seq, "content": session_id}

    async def delete_memory_node(self, memory_id):
        return {"status": "succeeded", "memory_id": memory_id}

    async def list_skills(self):
        return [{"skill_id": "desktop-assistant", "enabled": True}]

    async def create_skill(self, **params):
        return {**params, "source": "user", "enabled": True}

    async def update_skill(self, **params):
        return {**params, "source": "user", "enabled": True}

    async def set_skill_enabled(self, skill_id, enabled):
        return {"skill_id": skill_id, "enabled": enabled}

    async def delete_skill(self, skill_id):
        return {"status": "succeeded", "skill_id": skill_id}

    async def list_notifications(self, *, pending_only=True):
        return [{"notification_id": "ntf_1", "pending": pending_only}]

    async def acknowledge_notification(self, notification_id, channel,
                                       receipt="presented"):
        return {"notification_id": notification_id, "channel": channel,
                "receipt": receipt, "status": "delivered"}

    async def close(self):
        self.closed = True


class EngineBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.socket_path = Path(self.temporary.name) / "engine.sock"
        self.application = None

        def factory(publish):
            self.application = FakeApplication(publish)
            return self.application

        self.server = EngineServer(self.socket_path, factory)
        await self.server.start()
        self.events = []
        self.client = EngineClient(self.socket_path, self.events.append)
        await self.client.connect()
        await asyncio.sleep(0)

    async def asyncTearDown(self):
        await self.client.close()
        await self.server.close()
        self.temporary.cleanup()

    async def test_wechat_listener_reports_runtime_state(self) -> None:
        async def status() -> object:
            return await self.client.request("wechat_listener_status")

        self.assertEqual(await status(), {"state": "disabled"})
        runs = Mock(spec=EventRuns, inbox=Mock())
        source = Mock(status=Mock(return_value={"running": False, "error": ""}))
        integration = ExternalEventIntegration(runs, {"wechat": source})
        self.application.external_events = integration
        self.assertEqual(await status(), {"state": "starting"})
        source.status.return_value["running"] = True
        self.assertEqual(await status(), {"state": "listening"})
        source.status.return_value["error"] = "/private/account/fixture"
        self.assertEqual(await status(), {"state": "unavailable"})
        source.status.return_value["error"] = ""
        integration.source_errors["wechat"] = "FixtureError"
        self.assertEqual(await status(), {"state": "unavailable"})
        runs.inbox.status.assert_not_called()

    async def test_engine_close_does_not_wait_for_connected_panel(self):
        await asyncio.wait_for(self.server.close(), 1)
        self.assertTrue(self.application.closed)
        self.assertFalse(self.socket_path.exists())
        self.assertIsNone(self.server.lock_stream)

    async def test_commands_cross_process_contract_and_events_return_state(self):
        self.assertFalse(self.application.state.context_enabled)
        result = await self.client.request("submit_text", {"goal": "打开音乐"})
        self.assertEqual(result, {"status": "accepted", "goal": "打开音乐"})
        await self.client.request("toggle_context")
        await asyncio.sleep(0)
        state = [event for event in self.events if event.get("type") == "context.updated"][-1]
        self.assertTrue(state["state"]["context_enabled"])

    async def test_explicit_companion_mode_and_boolean_validation_cross_ipc(self) -> None:
        self.assertFalse(self.application.state.game_companion_enabled)
        result = await self.client.request("set_game_companion_mode", {"enabled": True})
        self.assertEqual(result, {"status": "succeeded", "enabled": True})
        self.assertTrue(self.application.state.game_companion_enabled)
        with self.assertRaisesRegex(RuntimeError, "布尔值"):
            await self.client.request("set_game_companion_mode", {"enabled": "false"})
        self.assertTrue(self.application.state.game_companion_enabled)
        await self.client.request("set_game_companion_mode", {"enabled": False})
        self.assertFalse(self.application.state.game_companion_enabled)

    async def test_session_commands_cross_process_contract(self):
        created = await self.client.request("create_session", {"title": "游戏"})
        sessions = await self.client.request("list_sessions")
        events = await self.client.request("session_events", {
            "session_id": created["session_id"], "after_sequence": 3, "limit": 5})
        self.assertEqual(created["title"], "游戏")
        self.assertEqual(sessions[0]["session_id"], "ses_1")
        self.assertEqual(events[0]["sequence"], 4)

    async def test_current_and_all_cancellation_have_distinct_ipc_results(self):
        current = await self.client.request("cancel_task")
        self.assertEqual(current, {"status": "cancelled", "task_id": "current"})
        self.assertEqual(self.application.last_result["task_id"], "next")
        all_tasks = await self.client.request("cancel_all_tasks")
        self.assertEqual(all_tasks, {"status": "cancelled", "cancelled_queued": 2})

    async def test_context_commands_cross_process_contract(self):
        snapshot = await self.client.request(
            "context_snapshot", {"session_id": "ses_1"})
        entry = await self.client.request(
            "context_entry", {"session_id": "ses_1", "seq": "7"})
        self.assertEqual(snapshot["session_id"], "ses_1")
        self.assertEqual(len(snapshot["entries"]), 400)
        self.assertEqual(entry, {"status": "ready", "seq": 7, "content": "ses_1"})

    async def test_skill_commands_cross_process_contract(self):
        created = await self.client.request("create_skill", {
            "skill_id": "music-helper", "name": "Music Helper",
            "description": "控制音乐", "instructions": "播放音乐。"})
        disabled = await self.client.request("set_skill_enabled", {
            "skill_id": "music-helper", "enabled": False})
        listed = await self.client.request("list_skills")
        deleted = await self.client.request(
            "delete_skill", {"skill_id": "music-helper"})
        self.assertEqual(created["source"], "user")
        self.assertFalse(disabled["enabled"])
        self.assertEqual(listed[0]["skill_id"], "desktop-assistant")
        self.assertEqual(deleted["status"], "succeeded")

    async def test_notification_commands_cross_process_contract(self):
        listed = await self.client.request(
            "list_notifications", {"pending_only": True})
        acknowledged = await self.client.request("acknowledge_notification", {
            "notification_id": "ntf_1", "channel": "system",
            "receipt": "submitted"})
        self.assertTrue(listed[0]["pending"])
        self.assertEqual(acknowledged["status"], "delivered")

    async def test_memory_activation_rpc_and_event_broadcast(self):
        latest = await self.client.request("memory_activation")
        self.assertEqual(latest["activation_id"], "mact_fixture")
        self.application.publish({
            "type": "memory.activation",
            "occurred_at": 1.0,
            "activation": {"activation_id": "mact_live", "nodes": [], "edges": []},
        })
        for _ in range(40):
            if any(ev.get("type") == "memory.activation" for ev in self.events):
                break
            await asyncio.sleep(0.02)
        matched = [ev for ev in self.events if ev.get("type") == "memory.activation"]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["activation"]["activation_id"], "mact_live")

    async def test_unknown_command_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "未知 Engine 方法"):
            await self.client.request("erase_everything")

    async def test_disconnect_fails_new_requests(self):
        await self.client.close()
        with self.assertRaises(EngineDisconnected):
            await self.client.request("health")

    async def test_second_server_cannot_replace_live_engine_socket(self):
        other = EngineServer(self.socket_path, lambda publish: FakeApplication(publish))
        with self.assertRaisesRegex(RuntimeError, "另一个 BoxAgent Engine"):
            await other.start()
        await other.close()
        self.assertEqual((await self.client.request("health"))["status"], "ready")

    async def test_windows_endpoint_rejects_wrong_token(self):
        if not self.server.auth_token:
            self.skipTest("Windows TCP transport only")
        port = self.server.server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(b"wrong-token\n")
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
            self.assertEqual((await self.client.request("health"))["status"], "ready")
        finally:
            writer.close()
            await writer.wait_closed()

    @patch("boxagent.interfaces.engine.supervisor.asyncio.create_subprocess_exec",
           new_callable=AsyncMock)
    async def test_supervisor_starts_the_public_engine_entrypoint(self, spawn):
        process = Mock(returncode=0)
        spawn.return_value = process
        supervisor = EngineSupervisor(
            root=Path(self.temporary.name), socket_path=self.socket_path,
            log_path=Path(self.temporary.name) / "engine.log",
            task_provider="deepseek", context_size=960)

        await supervisor.start()

        command = spawn.await_args.args
        self.assertEqual(command[1:3], ("-m", "boxagent.entrypoints.engine"))
        self.assertIn("--task-provider", command)
        self.assertEqual(command[command.index("--context-interval") + 1], "0")
        supervisor.log_stream.close()
