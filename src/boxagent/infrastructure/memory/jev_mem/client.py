"""Jev-Mem 子进程适配器；桌宠主进程不直接导入重型模型依赖。"""

import asyncio
import contextlib
import json
import os
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from time import monotonic
from typing import Any

from boxagent.core.paths import SOURCE_ROOT
from boxagent.domain.memory.consolidation import (
    ConsolidationDeferred,
    ConsolidationPlan,
    ConsolidationSummary,
    SessionTurn,
)
from boxagent.domain.memory.contracts import BackendRecord, MemoryUnavailable
from boxagent.domain.memory.models import TaskMemoryResult

from .core.session_consolidation import parse_session_turn

STREAM_LIMIT = 16 * 1024 * 1024
QUERY_COOLDOWN_SECONDS = 1.0


class JevMemWorker:
    """Run Jev-Mem behind a serialized JSONL request/response boundary."""

    def __init__(self, *, python=None, cache_dir=None, backend="auto",
                 workspace=None, decision_api_key="", decision_base_url="",
                 decision_model="",
                 startup_timeout=90, request_timeout=30, command=None, log_path=None,
                 stream_limit: int = STREAM_LIMIT, durable_remember: bool = False):
        workspace = Path(workspace or Path.cwd())
        self.python = Path(python or workspace / ".runtime/jev-mem-venv/bin/python").expanduser()
        self.cache_dir = Path(cache_dir or workspace / ".runtime/pet/memory/jev-mem").expanduser()
        self.backend = backend
        self.startup_timeout = startup_timeout
        self.request_timeout = request_timeout
        self.command = list(command) if command else None
        self.workspace = workspace
        # One System One decision service (Aliyun or TypeSafe) behind the
        # SDK's TYPESAFE_* variables; the provider choice lives in bootstrap.
        self.decision_api_key = decision_api_key
        self.decision_base_url = decision_base_url
        self.decision_model = decision_model
        self.log_path = Path(log_path or workspace / ".runtime/pet/memory-worker.log")
        self.stream_limit = stream_limit
        self.durable_remember = durable_remember
        self.process = None
        self.stderr = None
        self.sequence = 0
        self.lock = asyncio.Lock()
        self._foreground_requests = 0
        self._last_query_end = float("-inf")

    def _command(self):
        if self.command:
            return self.command
        if not self.python.is_file():
            raise MemoryUnavailable(f"Jev-Mem Python 不存在：{self.python}")
        return [str(self.python), "-m", "boxagent.infrastructure.memory.jev_mem.worker",
                "--cache-dir", str(self.cache_dir),
                "--backend", self.backend,
                *(["--durable-remember"] if self.durable_remember else [])]

    def _environment(self) -> dict[str, str]:
        names = ("HOME", "PATH", "TMPDIR", "LANG", "LC_ALL", "HF_HOME",
                 "HF_HUB_CACHE", "TRANSFORMERS_CACHE", "XDG_CACHE_HOME",
                 "BOXAGENT_EMBEDDING_MODEL", "BOXAGENT_JEV_BATCH_MODE", "BOXAGENT_JEV_TRAVERSAL_CONCURRENCY",
                 "BOXAGENT_JEV_TRAVERSAL_POLICY", "BOXAGENT_JEV_ENTITY_HUB_DAMPING",
                 "BOXAGENT_JEV_SESSION_DIVERSITY", "BOXAGENT_JEV_USE_CLAIMS_CARDS",
                 "BOXAGENT_JEV_MAX_ENTITY_LINKS", "HF_HUB_OFFLINE",
                 "HF_ENDPOINT", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
                 "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "SYSTEMROOT", "WINDIR",
                 "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                 "PYTHONPYCACHEPREFIX")
        env = {name: os.environ[name] for name in names if name in os.environ}
        if self.decision_api_key:
            env["TYPESAFE_API_KEY"] = self.decision_api_key
            if self.decision_base_url:
                env["TYPESAFE_BASE_URL"] = self.decision_base_url
            if self.decision_model:
                env["TYPESAFE_DEFAULT_MODEL"] = self.decision_model
        elif self.backend == "jev" or (self.backend == "auto" and self.command is None):
            raise MemoryUnavailable(
                "长期记忆需要决策模型密钥"
                "（百炼需要 DASHSCOPE_API_KEY 和工作空间，方舟需要 ARK_API_KEY，TypeSafe 需要 TYPESAFE_API_KEY）")
        env.update(PYTHONPATH=str(SOURCE_ROOT), PYTHONUNBUFFERED="1", PYTHONUTF8="1", TOKENIZERS_PARALLELISM="false",
                   PYTHONDONTWRITEBYTECODE="1")
        return env

    async def _start_unlocked(self):
        if self.process and self.process.returncode is None:
            return False
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.stderr = self.log_path.open("ab")
        try:
            self.process = await asyncio.create_subprocess_exec(
                *self._command(), cwd=self.workspace, env=self._environment(),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=self.stderr,
                limit=self.stream_limit,
            )
            return True
        except Exception:
            self.stderr.close()
            self.stderr = None
            raise

    async def _stop_unlocked(self):
        process, self.process = self.process, None
        if process and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 3)
            except TimeoutError:
                process.kill()
                await process.wait()
        if process and process.stdin and not process.stdin.is_closing():
            process.stdin.close()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                await process.stdin.wait_closed()
        if process and process.stdout:
            with contextlib.suppress(Exception):
                await process.stdout.read()
        if self.stderr:
            self.stderr.close()
            self.stderr = None

    def consolidation_available(self) -> bool:
        return (
            self._foreground_requests == 0
            and not self.lock.locked()
            and monotonic() - self._last_query_end >= QUERY_COOLDOWN_SECONDS
        )

    async def _request(
        self, operation: str, *, idle_only: bool = False, **payload: object
    ) -> dict[str, Any]:
        if idle_only:
            if not self.consolidation_available():
                raise ConsolidationDeferred()
            return await self._exchange(operation, **payload)
        self._foreground_requests += 1
        try:
            return await self._exchange(operation, **payload)
        finally:
            if operation == "query":
                self._last_query_end = monotonic()
            self._foreground_requests -= 1

    async def _exchange(self, operation: str, **payload: object) -> dict[str, Any]:
        async with self.lock:
            started = await self._start_unlocked()
            self.sequence += 1
            request_id = self.sequence
            request = {"id": request_id, "operation": operation, **payload}
            timeout = self.startup_timeout if started else self.request_timeout
            try:
                self.process.stdin.write((json.dumps(request, ensure_ascii=False) + "\n").encode())
                await self.process.stdin.drain()
                line = await asyncio.wait_for(self.process.stdout.readline(), timeout)
                if not line:
                    returncode = self.process.returncode
                    await self._stop_unlocked()
                    raise MemoryUnavailable(f"Memory Worker 已退出：{returncode}")
                response = json.loads(line)
                if response.get("id") != request_id:
                    await self._stop_unlocked()
                    raise MemoryUnavailable("Memory Worker 返回了错位的请求 ID")
                if not response.get("ok"):
                    error = response.get("error") or {}
                    raise MemoryUnavailable(error.get("message") or "Memory Worker 请求失败")
                return response.get("result", {})
            except (TimeoutError, BrokenPipeError, ValueError) as exc:
                await self._stop_unlocked()
                raise MemoryUnavailable(f"Memory Worker 协议失败：{type(exc).__name__}") from exc
            except asyncio.CancelledError:
                # A caller-level hard timeout must not leave an unread response
                # in stdout, otherwise the next request would consume a stale ID.
                await self._stop_unlocked()
                raise

    async def health(self):
        return await self._request("health")

    async def remember(self, observations):
        if not isinstance(observations, list) or not observations:
            raise ValueError("observations 必须是非空列表")
        return await self._request("remember", observations=observations)

    async def remember_narrative(self, checkpoint, *, metadata=None):
        if not isinstance(checkpoint, dict):
            raise ValueError("checkpoint 必须是 object")
        return await self._request(
            "remember_narrative", checkpoint=checkpoint,
            metadata=dict(metadata or {}))

    async def observe_assistant_message(self, observation: BackendRecord, *,
                                        user_text: str) -> BackendRecord:
        return await self._request("observe_assistant_message", observation=observation,
                                   user_text=user_text)

    async def record_task_result(self, result: TaskMemoryResult) -> BackendRecord:
        return await self._request("record_task_result", task=asdict(result))

    async def remember_episode(self, episode: dict[str, Any]) -> dict[str, Any]:
        from boxagent.domain.memory.visual import VisualEpisode
        validated = VisualEpisode.from_payload(episode)
        return await self._request("remember_episode", episode=validated.payload())

    async def forget_episode(self, evidence_id: str) -> dict[str, Any]:
        if not isinstance(evidence_id, str) or not evidence_id.strip() or len(evidence_id) > 160:
            raise ValueError("画面来源 ID 无效")
        return await self._request("forget_episode", evidence_id=evidence_id)

    async def session_turns(self, scope: str, session_id: str) -> list[SessionTurn]:
        result = await self._request(
            "session_turns", scope=scope, session_id=session_id, idle_only=True
        )
        raw: object = result.get("turns")
        if not isinstance(raw, list):
            raise MemoryUnavailable("Invalid session snapshot")
        return [parse_session_turn(row) for row in raw]

    async def consolidate_session(
        self, plan: ConsolidationPlan, turns: Sequence[SessionTurn], *,
        max_entity_links_per_node: int | None = None, reembed: bool = False,
        idle_only: bool = False,
    ) -> ConsolidationSummary:
        options: dict[str, object] = (
            {"max_entity_links_per_node": max_entity_links_per_node}
            if max_entity_links_per_node is not None else {}
        )
        if idle_only:
            options.update(idle_only=True, strict_snapshot=True)
        result = await self._request(
            "consolidate_session", plan=asdict(plan), turns=[asdict(turn) for turn in turns],
            reembed=reembed, **options,
        )
        if not isinstance(result, dict):
            raise MemoryUnavailable("Invalid consolidation response")

        def count(key: str) -> int:
            value = result.get(key)
            if type(value) is not int or value < 0:
                raise MemoryUnavailable(f"Invalid consolidation response field {key}")
            return value

        return {
            "turns_updated": count("turns_updated"), "links_created": count("links_created"),
            "claims_upserted": count("claims_upserted"), "cards_upserted": count("cards_upserted"),
            "revision": count("revision"),
        }

    async def query(self, question: str, *, top_k: int | None = None,
                    mode: str = "deep", scope: str | None = None) -> dict[str, Any]:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("question 必须是非空文本")
        if top_k is not None and (type(top_k) is not int or not 1 <= top_k <= 50):
            raise ValueError("top_k 必须在 1 到 50 之间")
        if mode not in {"direct", "deep"}:
            raise ValueError("mode 必须是 direct 或 deep")
        options: dict[str, object] = {} if top_k is None else {"top_k": top_k}
        if scope is not None:
            options["scope"] = scope
        return await self._request("query", question=question, mode=mode, **options)

    async def inspect(self, *, query="", selected_id=None, node_limit=100, edge_limit=200):
        if not isinstance(query, str) or len(query) > 500:
            raise ValueError("query 必须是不超过 500 个字符的文本")
        if selected_id is not None and (not isinstance(selected_id, str)
                                        or not selected_id.strip()
                                        or len(selected_id) > 200):
            raise ValueError("selected_id 必须是不超过 200 个字符的非空 ID")
        if type(node_limit) is not int or not 1 <= node_limit <= 200:
            raise ValueError("node_limit 必须在 1 到 200 之间")
        if type(edge_limit) is not int or not 0 <= edge_limit <= 500:
            raise ValueError("edge_limit 必须在 0 到 500 之间")
        return await self._request("inspect", query=query,
                                   selected_id=selected_id.strip() if selected_id else None,
                                   node_limit=node_limit, edge_limit=edge_limit)

    async def forget(self, memory_ids):
        if (not isinstance(memory_ids, list) or not memory_ids or len(memory_ids) > 50
                or any(not isinstance(item, str) or not item.strip() or len(item) > 200
                       for item in memory_ids)):
            raise ValueError("memory_ids 必须是 1 到 50 个非空记忆 ID")
        unique_ids = list(dict.fromkeys(item.strip() for item in memory_ids))
        return await self._request("forget", memory_ids=unique_ids)

    async def save(self):
        return await self._request("save")

    async def close(self):
        async with self.lock:
            if not self.process:
                return
            if self.process.returncode is None:
                self.sequence += 1
                request_id = self.sequence
                try:
                    self.process.stdin.write((json.dumps({"id": request_id, "operation": "shutdown"}) + "\n").encode())
                    await self.process.stdin.drain()
                    await asyncio.wait_for(self.process.stdout.readline(), 5)
                    self.process.stdin.close()
                    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                        await self.process.stdin.wait_closed()
                    await asyncio.wait_for(self.process.wait(), 5)
                    await self.process.stdout.read()
                except (TimeoutError, BrokenPipeError):
                    await self._stop_unlocked()
                    return
            await self._stop_unlocked()
