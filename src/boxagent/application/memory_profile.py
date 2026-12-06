"""User Profile projection built from admitted Jev-Mem observations."""

import asyncio
import inspect
import json
import logging
import os
import re
import time
import urllib.request
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Protocol, cast

from boxagent.domain.memory.contracts import BackendRecord, MemoryUnavailable, ProfileConstructor

logger = logging.getLogger(__name__)


ALLOWED_PREFIXES = (
    "identity.", "preferences.", "constraints.", "goals.",
    "relationships.", "shared_commitments.", "activities.", "experiences.", "interests.", "topics.",
)
_UNRESOLVED = frozenset({
    "likes this song", "this song", "that", "it", "这首歌", "喜欢这首歌", "这个", "那个",
})
_EXPLICIT_PROFILE = re.compile(
    r"我叫|叫我|我的名字|不是[^。！？\n]*是|更正|我不?喜欢|\b(?:my name is|call me)\b",
    re.IGNORECASE,
)


class _ContextualProfileConstructor(Protocol):
    async def propose(
        self, observation: str, current_fields: Mapping[str, BackendRecord],
        *, recent_context: Sequence[str] = (),
    ) -> list[BackendRecord]: ...


class _ObservationContextLoader(Protocol):
    async def __call__(
        self, session_id: str, source_event_id: str, *, observation: str = "",
    ) -> list[str]: ...


def _accepts_keyword(function: object, name: str) -> bool:
    if not callable(function):
        return False
    try:
        params = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return False
    keyword = params.get(name)
    return (
        keyword is not None and keyword.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY,
        )
    ) or any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in params.values())


def _unresolved(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() in _UNRESOLVED
    return isinstance(value, list) and any(_unresolved(item) for item in value)


def _item_key(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _append_items(
    record: BackendRecord, incoming: list[object], memory_id: str,
) -> tuple[list[object], dict[str, list[str]]]:
    value = record.get("value")
    previous: list[object] = value if isinstance(value, list) else [] if value is None else [value]
    items = {_item_key(item): item for item in previous}
    previous_sources: dict[str, list[str]] = record.get("item_sources") or {}
    legacy_sources: list[str] = record.get("source_memory_ids", [])
    sources = {key: list(previous_sources.get(key, legacy_sources)) for key in items}
    for item in incoming:
        key = _item_key(item)
        items.setdefault(key, item)
        provenance = sources.setdefault(key, [])
        if memory_id not in provenance:
            provenance.append(memory_id)
    return list(items.values()), sources


class JsonProfileStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.lock = asyncio.Lock()

    async def load(self) -> BackendRecord:
        async with self.lock:
            return await asyncio.to_thread(self._read)

    async def apply(
        self, patches: Iterable[BackendRecord], *, memory_id: str
    ) -> dict[str, object]:
        async with self.lock:
            profile = await asyncio.to_thread(self._read)
            fields = dict(profile.get("fields") or {})
            changed: list[dict[str, object]] = []
            removed: list[str] = []
            dirty = False
            for patch in patches:
                operation = patch.get("op")
                path = str(patch.get("path") or "").strip().strip("/").replace("/", ".")
                if not path.startswith(ALLOWED_PREFIXES):
                    continue
                if operation == "remove":
                    if fields.pop(path, None) is not None:
                        removed.append(path)
                    continue
                if operation not in {"add", "append", "replace"} or "value" not in patch:
                    continue
                value = patch["value"]
                if not isinstance(value, (str, int, float, bool, list)) or _unresolved(value):
                    continue
                current = dict(fields.get(path) or {})
                existing_value = current.get("value")
                confidence = min(1.0, max(0.0, float(patch.get("confidence", 0.8))))
                current_sources: list[str] = current.get("source_memory_ids", [])
                if operation == "append" or (
                    operation == "add" and isinstance(existing_value, list)
                    and isinstance(value, (str, list))
                ):
                    incoming: list[object] = value if isinstance(value, list) else [value]
                    if not incoming:
                        continue
                    merged, item_sources = _append_items(current, incoming, memory_id)
                    if merged == existing_value and item_sources == current.get("item_sources"):
                        continue
                    sources = list(dict.fromkeys(
                        source for items in item_sources.values() for source in items
                    ))
                    fields[path] = {
                        "value": merged,
                        "item_sources": item_sources,
                        "confidence": confidence,
                        "source_memory_ids": sources,
                        "updated_at": time.time(),
                    }
                    if merged != existing_value:
                        changed.append({"path": path, "value": merged})
                    dirty = True
                    continue
                if "item_sources" in current or existing_value != value:
                    current_sources = []
                fields[path] = {
                    "value": value,
                    "confidence": confidence,
                    "source_memory_ids": list(dict.fromkeys([*current_sources, memory_id])),
                    "updated_at": time.time(),
                }
                changed.append({"path": path, "value": value})
                dirty = True
            if not dirty and not removed:
                return {"version": int(profile.get("version") or 0),
                        "changed": [], "removed": []}
            profile = {"schema_version": 1,
                       "version": int(profile.get("version") or 0) + 1,
                       "fields": fields}
            await asyncio.to_thread(self._write, profile)
            return {"version": profile["version"], "changed": changed,
                    "removed": removed}

    async def forget(self, memory_id: str) -> list[str]:
        async with self.lock:
            profile = await asyncio.to_thread(self._read)
            fields, removed = dict(profile.get("fields") or {}), []
            changed = False
            for path, record in tuple(fields.items()):
                old_sources: list[str] = record.get("source_memory_ids", [])
                sources = [source for source in old_sources if source != memory_id]
                tracked: dict[str, list[str]] | None = record.get("item_sources")
                value = record.get("value")
                if tracked is not None and isinstance(value, list):
                    remaining: dict[str, list[str]] = {}
                    items: list[object] = []
                    for item in value:
                        key = _item_key(item)
                        item_sources = [
                            source for source in tracked.get(key, old_sources)
                            if source != memory_id
                        ]
                        if item_sources:
                            remaining[key] = item_sources
                            items.append(item)
                    if items and (remaining != tracked or sources != old_sources):
                        fields[path] = {
                            **record, "value": items, "item_sources": remaining,
                            "source_memory_ids": list(dict.fromkeys(
                                source for item_sources in remaining.values()
                                for source in item_sources
                            )),
                        }
                        changed = True
                    elif not items:
                        del fields[path]
                        removed.append(path)
                    continue
                if not sources:
                    del fields[path]
                    removed.append(path)
                elif sources != old_sources:
                    fields[path] = {**record, "source_memory_ids": sources}
                    changed = True
            if changed or removed:
                profile = {"schema_version": 1,
                           "version": int(profile.get("version") or 0) + 1,
                           "fields": fields}
                await asyncio.to_thread(self._write, profile)
            return removed

    def _read(self) -> BackendRecord:
        if not self.path.is_file():
            return {"schema_version": 1, "version": 0, "fields": {}}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"schema_version": 1, "version": 0, "fields": {}}
        return value if isinstance(value, dict) else {
            "schema_version": 1, "version": 0, "fields": {}}

    def _write(self, value: BackendRecord) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.path)


class DeepSeekProfileConstructor:
    """Generate a bounded JSON Patch only from a successful model response."""

    def __init__(self, *, api_key: str = "", base_url: str = "https://api.deepseek.com",
                 model: str = "deepseek-flash", timeout: float = 12,
                 on_usage: Callable[[Mapping[str, object]], None] | None = None) -> None:
        self.api_key = str(api_key or "")
        self.base_url = str(base_url).rstrip("/")
        self.model = model
        self.timeout = timeout
        self.on_usage = on_usage

    async def propose(
        self, observation: str, current_fields: Mapping[str, BackendRecord],
        *, recent_context: Sequence[str] = (),
    ) -> list[BackendRecord]:
        if not self.api_key:
            raise MemoryUnavailable("用户画像生成需要模型密钥，未更新画像")
        try:
            return await asyncio.to_thread(
                self._request, observation, current_fields, recent_context=recent_context,
            )
        except Exception as exc:
            logger.warning("profile proposal failed; profile unchanged", exc_info=True)
            raise MemoryUnavailable("用户画像生成失败，未更新画像") from exc

    def _request(
        self, observation: str, current_fields: Mapping[str, BackendRecord],
        *, recent_context: Sequence[str] = (),
    ) -> list[BackendRecord]:
        prompt: dict[str, object] = {
            "observation": observation,
            "current_profile_fields": dict(current_fields),
            "allowed_prefixes": list(ALLOWED_PREFIXES),
            "rules": [
                "Only record information explicitly stated by the user.",
                "Write values in the exact language of the observation. Do not translate.",
                "Skip transient commands, wake words, and bare questions.",
                "For explicit self-corrections of names, nicknames or preferences, use replace.",
                "Never output unresolved pronouns or vague values such as this song, "
                "likes this song, that, it, 这首歌, 喜欢这首歌, 这个 or 那个. Resolve them only "
                'when unambiguously named in recent_context; otherwise return {"patches":[]}.',
                "Use recent_context only to resolve references or clarify spelling in the current "
                "observation. Never add a fact based solely on an unconfirmed assistant reply.",
                "Do not infer sensitive traits, diagnoses, politics, income or sexuality.",
                "Return JSON only: {patches:[{op,path,value,confidence}]}",
                "Use add, append, replace, or remove. Keep values compact.",
                "Use append for distinct activities, experiences, interests, and topics.",
            ],
        }
        if recent_context:
            prompt["recent_context"] = list(recent_context)
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You construct a compact user profile from one admitted observation."
                        ),
                    },
                    {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
                ],
            }
        ).encode()
        request = urllib.request.Request(
            self.base_url + "/chat/completions", data=body,
            headers={"Authorization": "Bearer " + self.api_key,
                     "Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            payload = json.loads(response.read())
        if self.on_usage is not None:
            usage = payload.get("usage")
            self.on_usage(usage if isinstance(usage, dict) else {})
        content = payload["choices"][0]["message"]["content"].strip()
        if content.startswith("```"):
            content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content)
        result = json.loads(content)
        patches = result.get("patches") if isinstance(result, dict) else None
        if not isinstance(patches, list) or any(not isinstance(patch, dict) for patch in patches):
            raise ValueError("profile response must contain a patches list of objects")
        return patches


class ProfileProjector:
    def __init__(self, store: JsonProfileStore, constructor: ProfileConstructor, *,
                 context_loader: Callable[[str, str], Awaitable[list[str]]] | None = None,
                 on_delta: Callable[[dict[str, object]], Awaitable[None] | None] | None = None
                 ) -> None:
        self.store = store
        self.constructor = constructor
        self.context_loader = context_loader
        self.on_delta = on_delta

    async def observe(self, node: BackendRecord) -> dict[str, object] | None:
        metadata = dict(node.get("metadata") or {})
        scores = dict(metadata.get("jev_mem", {}).get("memory_type") or {})
        observation = str(node.get("content") or "")
        score = max(float(scores.get(name) or 0)
                    for name in ("preference", "semantic", "procedural"))
        explicit = metadata.get("explicit") or _EXPLICIT_PROFILE.search(observation)
        if score < 0.4 and not explicit:
            return None
        profile = await self.store.load()
        fields = profile.get("fields", {})
        if _accepts_keyword(self.constructor.propose, "recent_context"):
            recent: list[str] = []
            session_id = metadata.get("session_id")
            loader = self.context_loader
            if loader is not None and isinstance(session_id, str) and session_id:
                event = metadata.get("source_event_id")
                source_event_id = event if isinstance(event, str) else ""
                related = metadata.get("source_event_ids")
                if not source_event_id and isinstance(related, (list, tuple)):
                    source_event_id = next((item for item in related if isinstance(item, str)), "")
                try:
                    if _accepts_keyword(loader, "observation"):
                        recent = await cast(_ObservationContextLoader, loader)(
                            session_id, source_event_id, observation=observation)
                    else:
                        recent = await loader(session_id, source_event_id)
                except Exception as exc:
                    logger.warning("profile context unavailable: %s", type(exc).__name__)
            patches = await cast(_ContextualProfileConstructor, self.constructor).propose(
                observation, fields, recent_context=recent,
            )
        else:
            patches = await self.constructor.propose(observation, fields)
        delta = await self.store.apply(patches, memory_id=str(node.get("id") or ""))
        if (delta.get("changed") or delta.get("removed")) and self.on_delta:
            result = self.on_delta(delta)
            if asyncio.iscoroutine(result):
                await result
        return delta

    async def forget(self, memory_id: str) -> list[str]:
        return await self.store.forget(memory_id)

    async def snapshot(self) -> BackendRecord:
        return await self.store.load()
