"""Codex App Server process and JSON-RPC session."""

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, Literal, Protocol, TextIO

from boxagent.agent.runtime.contracts import ToolObservationSink
from boxagent.agent.runtime.models import ModelProfile, RuntimeMessage
from boxagent.core.paths import RESOURCE_ROOT as PROJECT_ROOT
from boxagent.infrastructure.runtimes.codex.computer_use import (
    MacComputerUseService,
    resolve_computer_use_client,
    resolve_computer_use_home,
)
from boxagent.infrastructure.runtimes.codex.skills import CodexSkillAdapter, SkillPolicyProvider
from boxagent.infrastructure.runtimes.codex.windows_skill import (
    WINDOWS_INSTRUCTIONS,
    WINDOWS_TOOL_NAMES,
    WindowsSkill,
)

type _RpcObject = dict[str, Any]
type _ThreadState = Literal["reused", "resumed", "started"]
type _ToolCallback = Callable[[str, _RpcObject], Awaitable[_RpcObject]]
type _Approval = Callable[[_RpcObject], Awaitable[bool]]
type _Progress = Callable[[str, str], None]

_DESKTOP_PROBE_BUDGET = 8.0


class _Log(Protocol):
    def __call__(self, event: str, /, **data: object) -> None: ...


class _PermissionCheck(Protocol):
    def __call__(self, params: _RpcObject, /, *, stopped: bool) -> bool: ...


def _native_service_starting(result: _RpcObject) -> bool:
    return bool(result.get("isError")) and any(
        part.get("type") == "text" and (
            "codex app-server exited before returning" in str(part.get("text", ""))
            or "bootstrapTimedOut" in str(part.get("text", ""))
        )
        for part in result.get("content", []) if isinstance(part, dict)
    )


def resolve_codex_runtime(workspace: str | Path = PROJECT_ROOT) -> Path:
    workspace = Path(workspace)
    codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    candidates = []
    if configured := os.environ.get("BOXAGENT_CODEX_BIN"):
        candidates.append(Path(configured).expanduser())
    candidates.extend([
        workspace / ".runtime/codex-0.153.0/codex",
        codex_home / "plugins/.plugin-appserver/codex-cli/bin/codex",
    ])
    if executable := shutil.which("codex"):
        candidates.append(Path(executable))
    if sys.platform == "darwin":
        launcher = Path("ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
        candidates.extend([
            Path("/Applications") / launcher,
            Path.home() / "Applications" / launcher,
        ])
    for candidate in candidates:
        candidate = candidate.resolve()
        if (
            candidate.is_file()
            and candidate.with_name(
                "codex-code-mode-host.exe" if os.name == "nt" else "codex-code-mode-host"
            ).is_file()
        ):
            return candidate
    raise RuntimeError("找不到同时包含 codex 和 codex-code-mode-host 的运行时；"
                       "可通过 BOXAGENT_CODEX_BIN 指定")


class CodexAppServer:
    """Own one long-lived App Server process and one reusable Codex thread."""

    def __init__(
        self,
        *,
        output: str | Path,
        on_tool_call: _ToolCallback,
        approve: _Approval,
        current_app: Callable[[], str],
        report: _Progress,
        log: _Log,
        auto_approve: bool = True,
        runtime_resolver: Callable[[], Path] | None = None,
        workspace: str | Path = PROJECT_ROOT,
        model_profile: ModelProfile | None = None,
        permission_check: _PermissionCheck | None = None,
        codex_home: str | Path | None = None,
        skill_service: SkillPolicyProvider | None = None,
        on_tool_observed: ToolObservationSink | None = None,
        windows_skill_loader: Callable[[], WindowsSkill] | None = None,
        computer_use_enabled: bool = True,
    ) -> None:
        self.output = Path(output)
        self.on_tool_call = on_tool_call
        self.on_tool_observed = on_tool_observed
        self.native_tool_calls: dict[str, _RpcObject] = {}
        self.observed_native_calls: set[str] = set()
        self.approve = approve
        self.current_app = current_app
        self.report = report
        self.log = log
        self.auto_approve = auto_approve
        self.workspace = Path(workspace)
        self.codex_home = Path(codex_home) if codex_home else None
        self.computer_use_home = resolve_computer_use_home()
        self.computer_use_enabled = computer_use_enabled
        self.windows_skill_loader = windows_skill_loader
        self.windows_skill: WindowsSkill | None = None
        self.discovery_thread_id: str | None = None
        self.runtime_resolver = runtime_resolver or (
            lambda: resolve_codex_runtime(self.workspace))
        self.model_profile = model_profile
        self.permission_check = permission_check or self._default_permission_check

        def skill_log(event: str, /, **data: object) -> None:
            self.log(event, **data)

        self.skill_adapter = (
            CodexSkillAdapter(skill_service, workspace=self.workspace, log=skill_log)
            if skill_service else None
        )
        self.process: asyncio.subprocess.Process | None = None
        self.reader: asyncio.Task[None] | None = None
        self.stderr: TextIO | None = None
        self.client: Path | None = None
        self.mac_service: MacComputerUseService | None = None
        self.desktop_ready = False
        self.pending: dict[int, asyncio.Future[_RpcObject]] = {}
        self.callbacks: set[asyncio.Task[None]] = set()
        self.sequence = 0
        self.thread_id: str | None = None
        self.turn_id: str | None = None
        self.thread_signature: tuple[str, str, str, tuple[str, ...]] | None = None
        self.completed: asyncio.Future[_RpcObject] | None = None
        self.agent_text = ""
        self.turn_input_messages: list[str] = []
        self.turn_metadata: dict[str, str | int | None] | None = None
        self.tools: list[_RpcObject] = []
        self.discovered_tools: list[_RpcObject] = []
        self.discovered_skills: list[_RpcObject] = []
        self.skills_changed = False
        self.stopped = False
        self.cleanup_status = "not_started"

    @staticmethod
    def _default_permission_check(params: _RpcObject, *, stopped: bool = False) -> bool:
        return (not stopped and params.get("serverName") == "boxagent_cua"
                and params.get("requestedSchema", {}).get("properties") == {})

    def bind_task(
        self,
        *,
        on_tool_call: _ToolCallback,
        approve: _Approval,
        current_app: Callable[[], str],
        report: _Progress,
        log: _Log,
        auto_approve: bool = True,
        on_tool_observed: ToolObservationSink | None = None,
    ) -> None:
        """Route callbacks for the one task currently leasing this process."""
        self.on_tool_call = on_tool_call
        self.on_tool_observed = on_tool_observed
        self.native_tool_calls.clear()
        self.observed_native_calls.clear()
        self.approve = approve
        self.current_app = current_app
        self.report = report
        self.log = log
        self.auto_approve = auto_approve
        self.stopped = False
        self.turn_id = None
        self.completed = None
        self.agent_text = ""
        self.turn_input_messages = []
        self.turn_metadata = None
        self.cleanup_status = "not_started"

    def launch_environment(self) -> dict[str, str]:
        env = {
            key: os.environ[key]
            for key in (
                "HOME",
                "PATH",
                "TMPDIR",
                "LANG",
                "CODEX_HOME",
                "SYSTEMROOT",
                "WINDIR",
                "TEMP",
                "TMP",
                "USERPROFILE",
            )
            if key in os.environ
        }
        profile = self.model_profile
        if self.codex_home:
            self.codex_home.mkdir(parents=True, exist_ok=True)
            env["CODEX_HOME"] = str(self.codex_home)
        if profile and profile.api_key_env and profile.api_key:
            env[profile.api_key_env] = profile.api_key
        return env

    def model_config_overrides(self) -> list[str]:
        profile = self.model_profile
        if profile is None:
            return []
        overrides = [
            "model=" + json.dumps(profile.model),
            "model_provider=" + json.dumps(profile.provider),
        ]
        if not profile.is_custom_provider:
            return overrides
        if not profile.base_url or not profile.api_key_env or not profile.model_catalog:
            raise RuntimeError(f"模型供应商 {profile.provider} 的配置不完整")
        if not profile.api_key:
            raise RuntimeError(f"未配置 {profile.api_key_env}，无法启动 {profile.display_name}")
        if not profile.model_catalog.is_file():
            raise RuntimeError(f"模型目录不存在：{profile.model_catalog}")
        prefix = f"model_providers.{profile.provider}"
        overrides.extend([
            f"{prefix}.name=" + json.dumps(profile.display_name),
            f"{prefix}.base_url=" + json.dumps(profile.base_url),
            f"{prefix}.env_key=" + json.dumps(profile.api_key_env),
            f"{prefix}.wire_api=\"responses\"",
            "model_catalog_json=" + json.dumps(str(profile.model_catalog)),
            "model_reasoning_effort=\"high\"",
            "web_search=\"disabled\"",
        ])
        return overrides

    def launch_arguments(self, executable: Path, client: Path | None) -> list[str]:
        if not self.computer_use_enabled:
            arguments = [str(executable), "app-server", "--stdio"]
            # Dedicated event hosts have no CU server, shell or delegated agents.
            for override in (
                "mcp_servers={}",
                "features.shell_tool=false",
                "features.apps=false",
                "features.multi_agent=false",
                "features.multi_agent_v2=false",
                "features.code_mode_host=false",
                "features.skill_search=false",
                "features.skill_mcp_dependency_install=false",
                "features.view_image=false",
                "project_doc_max_bytes=0",
                'web_search="disabled"',
            ):
                arguments.extend(("-c", override))
            for override in self.model_config_overrides():
                arguments.extend(("-c", override))
            return arguments
        if self.windows_skill is not None:
            arguments = [str(executable), "app-server", "--stdio", "-c",
                         self.windows_skill.config_override()]
            for override in self.model_config_overrides():
                arguments.extend(("-c", override))
            return arguments
        mcp = 'mcp_servers.boxagent_cua={command=' + json.dumps(str(client)) + ',args=["mcp"]}'
        # 保留原生结束通知；显式清理用于取消和异常路径。
        # 两条路径都依赖工具调用携带同一轮次的元数据，返回成功不等于浮层已消失。
        notifier = (
            [
                sys.executable,
                "-c",
                "import os,subprocess,sys; os.environ['CODEX_HOME']=sys.argv[1]; "
                "sys.exit(subprocess.call(sys.argv[2:]))",
                str(self.computer_use_home),
                str(client),
                "turn-ended",
            ]
            if os.name == "nt"
            else ["/usr/bin/env", f"CODEX_HOME={self.computer_use_home}", str(client), "turn-ended"]
        )
        notify = "notify=" + json.dumps(notifier)
        arguments = [str(executable), "app-server", "--stdio", "-c", mcp,
                     "-c", notify]
        if self.mac_service:
            for key, value in self.mac_service.environment().items():
                arguments.extend(("-c", f"mcp_servers.boxagent_cua.env.{key}="
                                  + json.dumps(value, ensure_ascii=False)))
        for override in self.model_config_overrides():
            arguments.extend(("-c", override))
        return arguments

    async def send(self, message: _RpcObject) -> None:
        process = self.process
        if process is None or process.returncode is not None or process.stdin is None:
            raise RuntimeError("任务执行器已断开")
        process.stdin.write((json.dumps(message) + "\n").encode())
        await process.stdin.drain()

    async def rpc(self, method: str, params: _RpcObject, timeout: float = 120) -> _RpcObject:
        self.sequence += 1
        request_id = self.sequence
        future: asyncio.Future[_RpcObject] = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        started = time.monotonic()
        self.log("rpc_started", request_id=request_id, method=method, timeout=timeout)
        try:
            await self.send({"id": request_id, "method": method, "params": params})
            result = await asyncio.wait_for(future, timeout)
            self.log("rpc_finished", request_id=request_id, method=method,
                     duration=round(time.monotonic() - started, 3))
            return result
        except BaseException as exc:
            self.log("rpc_failed", request_id=request_id, method=method, error=repr(exc),
                     duration=round(time.monotonic() - started, 3))
            raise
        finally:
            self.pending.pop(request_id, None)

    async def read(self) -> None:
        error: Exception = RuntimeError("Codex 执行器连接已结束")
        try:
            process = self.process
            if process is None or process.stdout is None:
                raise error
            while line := await process.stdout.readline():
                message: object = json.loads(line)
                if not isinstance(message, dict):
                    raise ValueError("Codex JSON-RPC 消息必须是对象")
                method = message.get("method")
                if method in {"error", "turn/completed", "item/started", "item/completed"}:
                    params = message.get("params", {})
                    item = params.get("item", {})
                    self.log("server_event", method=method, item_type=item.get("type"),
                             item_id=item.get("id"),
                             turn={key: params.get("turn", {}).get(key)
                                   for key in ("id", "status", "error")}
                             if method == "turn/completed" else None,
                             error=params.get("error"))
                elif method in {"thread/tokenUsage/updated", "thread/compacted"}:
                    self.log("runtime_context", method=method, params=message.get("params", {}))
                elif method == "skills/changed":
                    self.skills_changed = True
                    self.log("skills_changed")
                if method in {"item/started", "item/completed"}:
                    await self.observe_native_tool_event(method, message.get("params", {}))
                if method and "id" in message:
                    task = asyncio.create_task(self.callback(message))
                    self.callbacks.add(task)
                    task.add_done_callback(self.callbacks.discard)
                elif isinstance(request_id := message.get("id"), int) and (
                    future := self.pending.get(request_id)
                ) is not None:
                    if not future.done():
                        if "error" in message:
                            future.set_exception(RuntimeError(str(message["error"])))
                        else:
                            result = message.get("result")
                            if result is None:
                                future.set_result({})
                            elif isinstance(result, dict):
                                future.set_result(result)
                            else:
                                future.set_exception(ValueError("Codex JSON-RPC 结果必须是对象"))
                elif method == "turn/completed" and self.completed and not self.completed.done():
                    turn = message["params"]["turn"]
                    if turn.get("id") == self.turn_id:
                        self.completed.set_result(turn)
                elif method == "item/completed":
                    params = message.get("params", {})
                    item = params.get("item", {})
                    if params.get("turnId") == self.turn_id and item.get("type") == "agentMessage":
                        self.agent_text = item.get("text", "")
                        self.log("agent_message", text=self.agent_text)
        except Exception as exc:
            error = exc
            self.log("reader_failed", error=repr(exc), traceback=traceback.format_exc())
        finally:
            self.desktop_ready = False
            futures = list(self.pending.values())
            if self.completed is not None:
                futures.append(self.completed)
            for future in futures:
                if not future.done():
                    future.set_exception(error)

    async def observe_native_tool_event(self, method: str, params: _RpcObject) -> None:
        """Persist actual native results before accepting the turn's final report."""
        item = params.get("item") or {}
        if (params.get("turnId") != self.turn_id or not self.turn_id
                or item.get("type") != "mcpToolCall"
                or item.get("server") != ("node_repl" if self.windows_skill else "boxagent_cua")
                or self.on_tool_observed is None):
            return
        call_id = item.get("id")
        native_operation = item.get("tool")
        if not isinstance(native_operation, str):
            return
        operation = (
            WINDOWS_TOOL_NAMES.get(native_operation) if self.windows_skill else native_operation
        )
        allowed = {tool.get("name") for tool in self.tools}
        if not isinstance(call_id, str) or f"desktop_{operation}" not in allowed:
            return
        if method == "item/started":
            if call_id not in self.observed_native_calls:
                self.native_tool_calls[call_id] = item
            return
        started = self.native_tool_calls.pop(call_id, None)
        if started is None or call_id in self.observed_native_calls:
            return
        if started.get("tool") != native_operation or item.get("status") not in {
            "completed",
            "failed",
        }:
            return
        arguments = started.get("arguments")
        result = item.get("result")
        if not isinstance(arguments, dict):
            return
        if not isinstance(result, dict) or not isinstance(result.get("content"), list):
            if item.get("status") != "failed":
                return
            result = {
                "content": [{"type": "text", "text": str(item.get("error") or "原生工具调用失败")}]
            }
        response = {
            **result,
            "isError": item.get("status") != "completed" or bool(result.get("isError")),
        }
        await self.on_tool_observed(str(operation), arguments, response)
        self.observed_native_calls.add(call_id)
        self.log("native_tool_observed", call_id=call_id, operation=operation,
                 success=not response["isError"])

    async def callback(self, message: _RpcObject) -> None:
        method, params = message["method"], message.get("params", {})
        try:
            if method == "item/tool/call":
                result = await self.on_tool_call(params.get("tool"), params.get("arguments", {}))
            elif method == "mcpServer/elicitation/request":
                app = self.current_app()
                self.log("approval_requested", app=app, message=params.get("message"))
                policy_params = dict(params)
                if self.windows_skill and params.get("serverName") == "node_repl":
                    policy_params["serverName"] = "boxagent_cua"
                accepted = self.permission_check(policy_params, stopped=self.stopped)
                if accepted and not self.auto_approve:
                    self.report("approval", "等待你的授权")
                    accepted = await self.approve({**params, "app": app})
                accepted = accepted and not self.stopped
                result = {"action": "accept", "content": {}} if accepted else {"action": "decline"}
                self.log("approval_resolved", accepted=bool(accepted), automatic=self.auto_approve)
            else:
                await self.send({"id": message["id"], "error": {
                    "code": -32601, "message": "暂不支持此宿主回调"}})
                return
            await self.send({"id": message["id"], "result": result})
        except Exception as exc:
            self.log("callback_failed", method=method, error=repr(exc),
                     traceback=traceback.format_exc())
            with contextlib.suppress(Exception):
                await self.send(
                    {"id": message["id"], "error": {"code": -32603, "message": str(exc)}}
                )

    async def discover_tools(self) -> list[_RpcObject]:
        bootstrap = await self.rpc(
            "thread/start",
            {
                "cwd": str(self.workspace),
                "ephemeral": True,
                "approvalPolicy": "on-request",
                "sandbox": "read-only",
            },
        )
        self.log("tool_discovery_thread_started", thread_id=bootstrap.get("thread", {}).get("id"))
        self.discovery_thread_id = bootstrap.get("thread", {}).get("id")
        server_name = "node_repl" if self.windows_skill else "boxagent_cua"
        async with asyncio.timeout(
            self.windows_skill.startup_timeout + 10 if self.windows_skill else 30
        ):
            while True:
                inventory = await self.rpc("mcpServerStatus/list", {})
                server = next((item for item in inventory.get("data", [])
                               if item["name"] == server_name), None)
                if server and server.get("tools"):
                    tools = server["tools"]
                    tools = list(tools.values()) if isinstance(tools, dict) else tools
                    if not isinstance(tools, list) or not all(
                        isinstance(tool, dict) for tool in tools
                    ):
                        raise ValueError("Codex Computer Use 工具清单格式无效")
                    if self.windows_skill:
                        tools = [{**tool, "name": WINDOWS_TOOL_NAMES[tool["name"]]}
                                 for tool in tools if tool.get("name") in WINDOWS_TOOL_NAMES]
                        if not any(tool["name"] == "windows_js" for tool in tools):
                            raise RuntimeError("Windows Computer Use 缺少 node_repl js 工具")
                    return tools
                if self.stopped:
                    raise asyncio.CancelledError
                await asyncio.sleep(.2)

    async def _launch_mac_service(self, service: MacComputerUseService) -> None:
        try:
            await service.launch()
        except (OSError, subprocess.SubprocessError) as exc:
            # An already-running service can still answer the readiness probe.
            self.log("desktop_service_launch_failed", error=str(exc))

    async def _desktop_probe(self, service: MacComputerUseService) -> _RpcObject:
        attempt = 0
        try:
            async with asyncio.timeout(_DESKTOP_PROBE_BUDGET):
                for attempt, delay in enumerate((0.0, 0.4, 1.2), start=1):
                    if delay:
                        await asyncio.sleep(delay)
                    if self.stopped:
                        raise asyncio.CancelledError
                    result = await self._call_tool("list_apps", {}, timeout=_DESKTOP_PROBE_BUDGET)
                    if not _native_service_starting(result):
                        break
                    if attempt == 1:
                        self.report("connecting", "正在重新连接桌面操作服务")
                        await self._launch_mac_service(service)
        except TimeoutError:
            # A slow inventory may still be running in the native service.
            result = {"isError": True, "content": [
                {"type": "text", "text": "桌面操作服务就绪检查超时。"}]}
        if not result.get("isError") and not (
            result.get("content") or result.get("structuredContent")
        ):
            result = {"isError": True, "content": [
                {"type": "text", "text": "桌面操作服务未返回应用列表。"}]}
        self.desktop_ready = not result.get("isError", False)
        self.log("desktop_service_probe", ready=self.desktop_ready, attempts=attempt)
        return result

    async def call_tool(self, operation: str, arguments: _RpcObject) -> _RpcObject:
        service = self.mac_service
        if service is None:
            return await self._call_tool(operation, arguments)
        for attempt in range(2):
            if not self.desktop_ready:
                probe = await self._desktop_probe(service)
                if not self.desktop_ready:
                    return {**probe, "content": [*probe.get("content", []),
                            {"type": "text", "text": "桌面服务尚未就绪，本次操作尚未发出。"}]}
                if operation == "list_apps" and not arguments:
                    return probe
            if self.stopped:
                raise asyncio.CancelledError
            try:
                result = await self._call_tool(operation, arguments)
            except (TimeoutError, ConnectionError):
                self.desktop_ready = False
                raise
            if not _native_service_starting(result):
                return result
            self.desktop_ready = False
            if attempt or operation not in {"list_apps", "get_app_state"}:
                break
            await self._launch_mac_service(service)
        return result

    async def _call_tool(self, operation: str, arguments: _RpcObject, *,
                         timeout: float = 120) -> _RpcObject:
        # RPC 顶层的 threadId 只负责路由；原生光标通过 MCP 元数据关联轮次。
        thread_id = self.thread_id or self.discovery_thread_id
        metadata: dict[str, object] = {"threadId": thread_id}
        if self.turn_metadata is not None:
            metadata["x-codex-turn-metadata"] = dict(self.turn_metadata)
        server_name = "boxagent_cua"
        if self.windows_skill:
            reverse = {value: key for key, value in WINDOWS_TOOL_NAMES.items()}
            if operation not in reverse:
                raise ValueError("Windows 技能工具未注册")
            operation, server_name = reverse[operation], "node_repl"
        return await self.rpc("mcpServer/tool/call", {
            "threadId": thread_id, "server": server_name, "tool": operation,
            "_meta": metadata, "arguments": arguments}, timeout=timeout)

    async def ensure_thread(
        self,
        *,
        model: str,
        instructions: str,
        preferred_thread_id: str | None = None,
        product_session_id: str | None = None,
    ) -> tuple[str, _ThreadState]:
        if self.windows_skill:
            instructions += "\n\n" + WINDOWS_INSTRUCTIONS + "\n\n" + self.windows_skill.instructions
        await self.refresh_skills(force=self.skills_changed)
        skill_signature = self.skill_adapter.signature if self.skill_adapter else ()
        signature = (model, instructions,
                     json.dumps(self.tools, sort_keys=True, ensure_ascii=False),
                     skill_signature)
        same_bound_thread = preferred_thread_id and self.thread_id == preferred_thread_id
        standalone_reuse = preferred_thread_id is None and product_session_id is None
        if self.thread_id and (same_bound_thread or standalone_reuse) \
                and self.thread_signature == signature:
            self.log("runtime_epoch_reused", thread_id=self.thread_id, model=model)
            return self.thread_id, "reused"
        configuration_changed = (
            self.thread_id == preferred_thread_id
            and self.thread_signature is not None
            and self.thread_signature != signature)
        # This App Server version accepts dynamicTools only on thread/start,
        # not thread/resume. After a process restart, restore Product history
        # into a fresh thread rather than silently losing the current tools.
        if preferred_thread_id and not configuration_changed and not self.tools:
            try:
                resumed = await self.rpc("thread/resume", {
                    "threadId": preferred_thread_id,
                    "cwd": str(self.workspace),
                    "approvalPolicy": "on-request", "sandbox": "read-only",
                    "model": model, "developerInstructions": instructions,
                })
                thread_id = self._required_id(resumed, "thread")
                self.thread_id = thread_id
                self.thread_signature = signature
                self.log("runtime_thread_resumed", thread_id=self.thread_id,
                         model=model, product_session_id=product_session_id)
                return thread_id, "resumed"
            except Exception as exc:
                self.log("runtime_thread_resume_failed", thread_id=preferred_thread_id,
                         model=model, product_session_id=product_session_id,
                         error=repr(exc))
        thread = await self.rpc("thread/start", {
            "cwd": str(self.workspace), "ephemeral": False,
            "approvalPolicy": "on-request", "sandbox": "read-only", "model": model,
            "developerInstructions": instructions, "dynamicTools": self.tools,
        })
        thread_id = self._required_id(thread, "thread")
        self.thread_id = thread_id
        self.thread_signature = signature
        self.log("runtime_epoch_started", thread_id=self.thread_id, model=model,
                 product_session_id=product_session_id)
        return thread_id, "started"

    @staticmethod
    def _required_id(payload: _RpcObject, key: str) -> str:
        record = payload.get(key)
        record_id = record.get("id") if isinstance(record, dict) else None
        if not isinstance(record_id, str) or not record_id:
            raise ValueError(f"Codex JSON-RPC 结果缺少 {key} ID")
        return record_id

    async def run_codex_turn(
        self,
        *,
        model: str,
        instructions: str,
        query: str,
        output_schema: dict[str, object],
        history: Sequence[RuntimeMessage] = (),
        history_delta: Sequence[RuntimeMessage] = (),
        evidence_context: str = "",
        preferred_thread_id: str | None = None,
        on_thread_bound: Callable[[str], object] | None = None,
        product_session_id: str | None = None,
        on_context_synced: Callable[[Sequence[RuntimeMessage]], object] | None = None,
    ) -> str:
        completion: asyncio.Future[_RpcObject] = asyncio.get_running_loop().create_future()
        self.completed = completion
        self.agent_text = ""
        thread_id, state = await self.ensure_thread(
            model=model, instructions=instructions,
            preferred_thread_id=preferred_thread_id,
            product_session_id=product_session_id)
        if on_thread_bound:
            binding = on_thread_bound(thread_id)
            if asyncio.iscoroutine(binding):
                await binding
        if self.stopped:
            raise asyncio.CancelledError
        selected_history = history if state == "started" else history_delta
        if selected_history:
            items = []
            for message in selected_history:
                if message.role not in {"user", "assistant"}:
                    raise ValueError("Codex 历史消息只支持 user/assistant role")
                items.append({
                    "type": "message",
                    "role": message.role,
                    "content": [{
                        "type": ("input_text" if message.role == "user"
                                 else "output_text"),
                        "text": message.content,
                    }],
                })
            await self.rpc("thread/inject_items", {
                "threadId": self.thread_id,
                "items": items,
            })
            self.log(
                "runtime_history_injected", thread_id=self.thread_id,
                message_count=len(items),
                first_sequence=selected_history[0].sequence,
                last_sequence=selected_history[-1].sequence,
                thread_state=state)
        turn_input = query
        if evidence_context:
            turn_input = evidence_context + "\n当前用户请求：\n" + query
        self.log(
            "runtime_request_sent", thread_id=self.thread_id,
            thread_state=state,
            injected_history=[{
                "role": message.role, "content": message.content,
                "sequence": message.sequence, "event_id": message.event_id,
                "source": message.source,
            } for message in selected_history],
            input=turn_input, output_schema=output_schema)
        # The Computer Use turn-ended notifier ignores an effectively empty
        # completion payload. Keep the user-visible request separately from the
        # augmented Runtime input so the native cursor overlay can be dismissed
        # without leaking recalled evidence into the notification payload.
        self.turn_input_messages = [query]
        turn_started_at_unix_ms = int(time.time() * 1000)
        turn = await self.rpc("turn/start", {"threadId": self.thread_id,
            "outputSchema": output_schema,
            "input": [{"type": "text", "text": turn_input, "text_elements": []}]})
        self.turn_id = self._required_id(turn, "turn")
        self.turn_metadata = {
            "session_id": self.thread_id,
            "thread_id": self.thread_id,
            "turn_id": self.turn_id,
            "model": model,
            "turn_started_at_unix_ms": turn_started_at_unix_ms,
        }
        self.log("turn_started", thread_id=self.thread_id, turn_id=self.turn_id)
        try:
            if on_context_synced:
                synced = on_context_synced(selected_history)
                if asyncio.iscoroutine(synced):
                    await synced
            result = await asyncio.wait_for(asyncio.shield(completion), 300)
            if self.stopped or result.get("status") == "interrupted":
                raise asyncio.CancelledError
            if result.get("status") != "completed":
                raise RuntimeError(
                    "后台执行未结束：" + str(result.get("error") or result.get("status"))
                )
        finally:
            if evidence_context and product_session_id:
                # Remove the closed task turn containing temporary evidence;
                # the next task restores formal query/outcome from Product
                # Session. Audit and side effects remain in task artifacts.
                try:
                    await self.rpc(
                        "thread/revert",
                        {"threadId": thread_id, "beforeTurnId": self.turn_id},
                        timeout=5,
                    )
                    self.log(
                        "runtime_reference_removed",
                        thread_id=thread_id,
                        turn_id=self.turn_id,
                        strategy="closed_turn_revert",
                    )
                except (Exception, asyncio.CancelledError) as exc:
                    self.log("runtime_reference_removal_failed", thread_id=thread_id)
                    # Never reuse a context whose reference expiry is unknown.
                    self.thread_id = None
                    self.thread_signature = None
                    if on_thread_bound:
                        invalidated = on_thread_bound("")
                        if asyncio.iscoroutine(invalidated):
                            await asyncio.shield(invalidated)
                    if isinstance(exc, asyncio.CancelledError):
                        raise
        return self.agent_text

    async def run_isolated_structured_turn(
        self, *, model: str, instructions: str, query: str, output_schema: dict[str, object]
    ) -> str:
        """Run a tool-free ephemeral turn without changing the task Thread."""
        completion: asyncio.Future[_RpcObject] = asyncio.get_running_loop().create_future()
        self.completed = completion
        self.agent_text = ""
        thread = await self.rpc("thread/start", {
            "cwd": str(self.workspace),
            "ephemeral": True,
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "model": model,
            "developerInstructions": instructions,
            "dynamicTools": [],
        })
        isolated_thread_id = self._required_id(thread, "thread")
        try:
            turn = await self.rpc("turn/start", {
                "threadId": isolated_thread_id,
                "outputSchema": output_schema,
                "input": [{"type": "text", "text": query, "text_elements": []}],
            })
            self.turn_id = self._required_id(turn, "turn")
            self.log("structured_turn_started", thread_id=isolated_thread_id,
                     turn_id=self.turn_id)
            result = await asyncio.wait_for(asyncio.shield(completion), 180)
            if result.get("status") != "completed":
                raise RuntimeError(
                    "结构化请求未完成：" + str(result.get("error") or result.get("status")))
            return self.agent_text
        finally:
            if self.completed is not None and not self.completed.done() and self.turn_id:
                with contextlib.suppress(Exception):
                    await self.rpc("turn/interrupt", {"threadId": isolated_thread_id,
                                                     "turnId": self.turn_id}, timeout=3)
            with contextlib.suppress(Exception):
                await self.rpc("thread/unsubscribe", {"threadId": isolated_thread_id}, timeout=3)
            self.turn_id = None
            self.completed = None
            self.cleanup_status = "not_needed"

    async def start(self) -> list[_RpcObject]:
        if self.process and self.process.returncode is None:
            await self.refresh_skills()
            return self.discovered_tools
        executable = self.runtime_resolver()
        if not self.computer_use_enabled:
            self.client = None
        elif self.windows_skill_loader:
            self.windows_skill = self.windows_skill_loader()
            self.client = self.windows_skill.command
        else:
            self.client = resolve_computer_use_client(self.computer_use_home)
        self.mac_service = MacComputerUseService.for_client(
            self.client, executable, self.computer_use_home)
        self.desktop_ready = False
        if self.mac_service:
            await self._launch_mac_service(self.mac_service)
        arguments = self.launch_arguments(executable, self.client)
        env = self.launch_environment()
        self.output.mkdir(parents=True, exist_ok=True)
        self.stderr = (self.output / "codex.log").open("w")
        self.report("connecting", "正在连接执行器")
        self.process = await asyncio.create_subprocess_exec(
            *arguments,
            cwd=self.workspace,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=self.stderr,
            limit=64 * 1024 * 1024,
        )
        self.log("process_started", pid=self.process.pid)
        if self.stopped:
            raise asyncio.CancelledError
        self.reader = asyncio.create_task(self.read())
        await self.rpc("initialize", {"clientInfo": {"name": "boxagent-pet", "version": "0.4.0"},
                                      "capabilities": {"experimentalApi": True}})
        await self.send({"method": "initialized"})
        await self.refresh_skills(force=True)
        self.discovered_tools = await self.discover_tools() if self.computer_use_enabled else []
        self.log("tools_discovered", count=len(self.discovered_tools))
        return self.discovered_tools

    async def refresh_skills(self, *, force: bool = False) -> list[_RpcObject]:
        if self.skill_adapter is None:
            return self.discovered_skills
        self.discovered_skills = await self.skill_adapter.sync(
            self.rpc, force=force)
        self.skills_changed = False
        return self.discovered_skills

    async def end_turn(self) -> None:
        if not self.thread_id or not self.turn_id:
            self.cleanup_status = "not_needed"
            return
        if self.windows_skill:
            try:
                result = await self.rpc("mcpServer/tool/call", {
                    "threadId": self.thread_id, "server": "node_repl", "tool": "turn_ended",
                    "arguments": {"hook_event_name": "Stop", "session_id": self.thread_id,
                                  "turn_id": self.turn_id}}, timeout=10)
                self.cleanup_status = "failed" if result.get("isError") else "notified"
            except Exception as exc:
                self.cleanup_status = "failed"
                self.log("windows_skill_cleanup_failed", error=repr(exc))
            finally:
                self.turn_id = None
                self.turn_input_messages = []
                self.turn_metadata = None
            return
        payload = {"type": "agent-turn-complete", "thread-id": self.thread_id,
                   "turn-id": self.turn_id, "cwd": str(self.workspace),
                   "client": "boxagent-pet",
                   "input-messages": self.turn_input_messages,
                   "last-assistant-message": self.agent_text}
        self.log("cursor_cleanup_started", thread_id=self.thread_id, turn_id=self.turn_id)
        try:
            # 原生服务会校验通知的调用来源。通过同一个 Codex 进程发送，
            # 避免桌宠直接启动客户端时内部请求失败却仍返回退出码 0。
            # 仅执行固定的原生结束命令；原生 IPC 需要与 MCP 客户端相同的系统访问。
            result = await self.rpc("command/exec", {
                "command": [str(self.client), "turn-ended", json.dumps(payload)],
                "cwd": str(self.workspace),
                # 通知程序用此目录查找原生服务；隔离的会话目录会导致静默跳过。
                "env": {"CODEX_HOME": str(self.computer_use_home)},
                "sandboxPolicy": {"type": "dangerFullAccess"},
                "timeoutMs": 8000,
            }, timeout=10)
            self.cleanup_status = "notified" if result.get("exitCode") == 0 else "failed"
            self.log("cursor_cleanup_finished", status=self.cleanup_status,
                     transport="app_server", returncode=result.get("exitCode"),
                     stdout=result.get("stdout", ""), stderr=result.get("stderr", ""))
        except Exception as exc:
            self.cleanup_status = "failed"
            self.log("cursor_cleanup_failed", error=repr(exc))
        finally:
            self.turn_id = None
            self.turn_input_messages = []
            self.turn_metadata = None

    async def interrupt(self) -> None:
        self.stopped = True
        if self.thread_id and self.turn_id and self.process and self.process.returncode is None:
            with contextlib.suppress(Exception):
                await self.rpc("turn/interrupt", {"threadId": self.thread_id,
                                                  "turnId": self.turn_id}, timeout=3)

    async def release_task(self) -> None:
        self.report("cleanup", "正在结束执行会话")
        for task in list(self.callbacks):
            task.cancel()
        await asyncio.gather(*self.callbacks, return_exceptions=True)
        await self.end_turn()
        if self.completed is not None and self.completed.done() and not self.completed.cancelled():
            self.completed.exception()
        self.completed = None
        self.agent_text = ""

    async def close(self) -> None:
        self.stopped = True
        await self.release_task()
        if self.process and self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
        if self.reader:
            await asyncio.gather(self.reader, return_exceptions=True)
        if self.stderr:
            self.stderr.close()
        self.log("process_exited", pid=self.process.pid if self.process else None,
                 returncode=self.process.returncode if self.process else None)
