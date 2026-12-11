"""Run explicit local checks without blocking the Engine event loop."""

import asyncio
from collections.abc import Callable
from typing import Literal

from boxagent.application.wechat.onboarding import Check, ConnectionChecks

type CheckKind = Literal["reading", "sending"]


def unavailable(kind: CheckKind, code: str, *, state: str = "unavailable") -> ConnectionChecks:
    check: Check = {"state": state, "code": code}
    if kind == "reading":
        return {"reading": check, "listening": check}
    return {"sending": check}


class WeChatDiagnostics:
    def __init__(self, check: Callable[[CheckKind], ConnectionChecks]) -> None:
        self._check = check
        self._running: asyncio.Task[ConnectionChecks] | None = None

    async def run(self, kind: CheckKind) -> ConnectionChecks:
        if self._running is not None and not self._running.done():
            return unavailable(kind, "wechat_check_busy")
        self._running = asyncio.create_task(asyncio.to_thread(self._check, kind))
        return await asyncio.shield(self._running)
