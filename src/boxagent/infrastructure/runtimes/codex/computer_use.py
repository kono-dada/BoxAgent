"""Locate the native Computer Use client used by the Codex Runtime."""

import asyncio
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from boxagent.core.errors import TaskFailure

_MAC_CLIENT = Path("Contents/SharedSupport/SkyComputerUseClient.app/Contents/MacOS/"
                   "SkyComputerUseClient")


@dataclass(frozen=True)
class MacComputerUseService:
    bundle: Path
    codex: Path
    native_home: Path

    @classmethod
    def for_client(
        cls, client: Path | None, codex: Path, native_home: Path,
    ) -> "MacComputerUseService | None":
        if sys.platform != "darwin" or client is None:
            return None
        for bundle in client.parents:
            if bundle.name == "Codex Computer Use.app" and bundle / _MAC_CLIENT == client:
                return cls(bundle, codex, native_home)
        return None

    def environment(self) -> dict[str, str]:
        return {"PATH": f"{self.codex.parent}{os.pathsep}{os.defpath}",
                "CODEX_HOME": str(self.native_home)}

    async def launch(self) -> None:
        # LaunchServices owns the signed UI agent and reuses an existing instance.
        command = ["/usr/bin/open", "-g", "-a", str(self.bundle)]
        for key, value in self.environment().items():
            command.extend(("--env", f"{key}={value}"))
        await asyncio.to_thread(subprocess.run, command, check=True, timeout=5,
                                capture_output=True)


def resolve_computer_use_home(codex_home: str | Path | None = None) -> Path:
    """定位原生服务的安装目录，与桌宠隔离的会话配置目录区分。"""
    if codex_home:
        return Path(codex_home)
    configured = os.environ.get("CODEX_HOME")
    return Path(configured) if configured is not None else Path.home() / ".codex"


def resolve_computer_use_client(codex_home: str | Path | None = None) -> Path:
    root = resolve_computer_use_home(codex_home)
    configured = os.environ.get("BOXAGENT_COMPUTER_USE_CLIENT")
    if configured:
        client = Path(configured).expanduser().resolve()
        if not client.is_file():
            raise TaskFailure(
                "computer_use_unavailable",
                "配置的电脑操作执行器不存在，请检查 BOXAGENT_COMPUTER_USE_CLIENT",
                detail=str(client),
            )
        return client
    if sys.platform != "darwin":
        raise TaskFailure(
            "computer_use_unavailable",
            "尚未配置 Windows 电脑操作执行器，无法执行此任务。请安装兼容的 Computer Use MCP "
            "执行器并设置 BOXAGENT_COMPUTER_USE_CLIENT，然后重启。",
        )
    client = root / "computer-use/Codex Computer Use.app" / _MAC_CLIENT
    if not client.is_file():
        raise TaskFailure("computer_use_unavailable", "未安装 Codex Computer Use 执行器")
    return client
