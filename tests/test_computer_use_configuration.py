import asyncio
import os
import tomllib
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

from boxagent.core.errors import TaskFailure
from boxagent.infrastructure.runtimes.codex.app_server import CodexAppServer
from boxagent.infrastructure.runtimes.codex.computer_use import (
    MacComputerUseService,
    resolve_computer_use_client,
)


def test_windows_missing_executor_reports_actionable_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BOXAGENT_COMPUTER_USE_CLIENT", raising=False)
    monkeypatch.setattr("sys.platform", "win32")
    with pytest.raises(TaskFailure, match="Windows 电脑操作执行器") as error:
        resolve_computer_use_client()
    assert error.value.code == "computer_use_unavailable"


def test_explicit_executor_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    executable = tmp_path / "client.exe"
    executable.touch()
    monkeypatch.setenv("BOXAGENT_COMPUTER_USE_CLIENT", str(executable))
    assert resolve_computer_use_client() == executable.resolve()


def test_missing_explicit_executor_reports_configuration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BOXAGENT_COMPUTER_USE_CLIENT", str(tmp_path / "missing.exe"))
    with pytest.raises(TaskFailure, match="执行器不存在") as error:
        resolve_computer_use_client()
    assert error.value.code == "computer_use_unavailable"


def test_mac_launch_targets_the_native_service_with_the_resolved_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.delenv("BOXAGENT_COMPUTER_USE_CLIENT", raising=False)
    bundle = tmp_path / "computer-use/Codex Computer Use.app"
    client = (bundle / "Contents/SharedSupport/SkyComputerUseClient.app"
              / "Contents/MacOS/SkyComputerUseClient")
    client.parent.mkdir(parents=True)
    client.touch()
    codex = tmp_path / "paired CLI/bin/codex"
    service = MacComputerUseService.for_client(
        resolve_computer_use_client(tmp_path), codex, tmp_path)
    assert service is not None
    with patch("subprocess.run") as launch:
        asyncio.run(service.launch())
    path = f"{codex.parent}{os.pathsep}{os.defpath}"
    launch.assert_called_once_with(
        ["/usr/bin/open", "-g", "-a", str(bundle), "--env", f"PATH={path}",
         "--env", f"CODEX_HOME={tmp_path}"], check=True, timeout=5, capture_output=True)
    server = _server(tmp_path)
    server.mac_service = service
    config = server.launch_arguments(codex, client)
    overrides = [arg for arg in config if arg.startswith("mcp_servers.boxagent_cua.env.")]
    assert tomllib.loads("\n".join(overrides))["mcp_servers"]["boxagent_cua"]["env"] == {
        "CODEX_HOME": str(tmp_path), "PATH": path}
    assert MacComputerUseService.for_client(tmp_path / "custom", codex, tmp_path) is None
    assert MacComputerUseService.for_client(None, codex, tmp_path) is None


def _server(tmp_path: Path) -> CodexAppServer:
    return CodexAppServer(output=tmp_path, on_tool_call=AsyncMock(), approve=AsyncMock(),
                          current_app=lambda: "", report=Mock(), log=Mock())


_EXIT = {"isError": True, "content": [{"type": "text", "text":
         "Computer Use server error -10005: codex app-server exited before returning a response"}]}
_APPS = {"content": [{"type": "text", "text": "Finder"}]}


@pytest.mark.parametrize(("probes", "calls"), [
    ([_EXIT, _APPS, _EXIT], ["list_apps", "list_apps", "click"]),
    ([TimeoutError()], ["list_apps"]),
    ([_EXIT, _EXIT, _EXIT], ["list_apps", "list_apps", "list_apps"]),
    ([{"isError": True, "content": [{"type": "text", "text": "permission denied"}]}],
     ["list_apps"]),
    ([{}], ["list_apps"]),
])
def test_mac_service_checks_readiness_before_dispatch(
    tmp_path: Path, probes: list[object], calls: list[str],
) -> None:
    server = _server(tmp_path)
    server.mac_service = MacComputerUseService(tmp_path, tmp_path / "codex", tmp_path)
    rpc = AsyncMock(side_effect=probes)
    with (patch.object(server, "rpc", rpc), patch.object(MacComputerUseService, "launch",
          new_callable=AsyncMock) as launch, patch("asyncio.sleep", new_callable=AsyncMock)):
        result = asyncio.run(server.call_tool("click", {"app": "Music"}))
    assert [call.args[1]["tool"] for call in rpc.await_args_list] == calls
    assert launch.await_count == int(len(calls) > 1)
    assert bool(result.get("isError")) == (probes[-1] != _APPS)


def test_mac_service_recovers_one_interrupted_window_read(tmp_path: Path) -> None:
    server = _server(tmp_path)
    server.mac_service = MacComputerUseService(tmp_path, tmp_path / "codex", tmp_path)
    server.desktop_ready = True
    state = {"content": [{"type": "text", "text": "Music window"}]}
    rpc = AsyncMock(side_effect=[_EXIT, _APPS, state])
    with (patch.object(server, "rpc", rpc), patch.object(MacComputerUseService, "launch",
          new_callable=AsyncMock) as launch):
        assert asyncio.run(server.call_tool("get_app_state", {"app": "Music"})) == state
    assert [call.args[1]["tool"] for call in rpc.await_args_list] == [
        "get_app_state", "list_apps", "get_app_state"]
    launch.assert_awaited_once()


def test_mac_service_reuses_readiness_across_task_leases(tmp_path: Path) -> None:
    server = _server(tmp_path)
    server.mac_service = MacComputerUseService(tmp_path, tmp_path / "codex", tmp_path)
    server.process = Mock(returncode=None)
    rpc = AsyncMock(return_value=_APPS)

    async def run_two_tasks() -> None:
        await server.call_tool("get_app_state", {"app": "Finder"})
        await server.release_task()
        server.bind_task(on_tool_call=AsyncMock(), approve=AsyncMock(), current_app=lambda: "",
                         report=Mock(), log=Mock())
        await server.start()
        await server.call_tool("get_app_state", {"app": "Finder"})

    with (patch.object(server, "rpc", rpc),
          patch.object(MacComputerUseService, "launch", new_callable=AsyncMock) as launch):
        asyncio.run(run_two_tasks())
    assert [call.args[1]["tool"] for call in rpc.await_args_list] == [
        "list_apps", "get_app_state", "get_app_state"]
    launch.assert_not_awaited()


def test_mac_service_times_out_once_without_dispatching_or_reopening(tmp_path: Path) -> None:
    server = _server(tmp_path)
    server.mac_service = MacComputerUseService(tmp_path, tmp_path / "codex", tmp_path)

    async def pending(method: str, params: dict[str, object], timeout: float) -> None:
        await asyncio.Event().wait()

    with (patch("boxagent.infrastructure.runtimes.codex.app_server._DESKTOP_PROBE_BUDGET", .02),
          patch.object(server, "rpc", AsyncMock(side_effect=pending)) as rpc,
          patch.object(MacComputerUseService, "launch", new_callable=AsyncMock) as launch):
        result = asyncio.run(server.call_tool("click", {"app": "Finder"}))
    assert result["isError"] and "就绪检查超时" in result["content"][0]["text"]
    assert [call.args[1]["tool"] for call in rpc.await_args_list] == ["list_apps"]
    launch.assert_not_awaited()
    assert not server.desktop_ready


def test_mac_service_rechecks_after_inflight_write_loses_transport(tmp_path: Path) -> None:
    server = _server(tmp_path)
    server.mac_service = MacComputerUseService(tmp_path, tmp_path / "codex", tmp_path)
    server.desktop_ready = True
    rpc = AsyncMock(side_effect=[ConnectionResetError(), _APPS, _APPS])

    async def run() -> None:
        with pytest.raises(ConnectionResetError):
            await server.call_tool("click", {"app": "Finder"})
        assert not server.desktop_ready
        await server.call_tool("get_app_state", {"app": "Finder"})
        assert server.desktop_ready

    with patch.object(server, "rpc", rpc):
        asyncio.run(run())
    assert [call.args[1]["tool"] for call in rpc.await_args_list] == [
        "click", "list_apps", "get_app_state"]
