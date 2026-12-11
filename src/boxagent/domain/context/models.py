"""Session Context Ledger records and their pure projections.

The ledger is an append-only log of model-visible context facts for one
Product Session. A ``context/rebuild`` record starts a new provider context
generation: entries before it stay in the timeline but leave the current
composition.
"""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Self, TypedDict

from boxagent.domain.context.estimate import estimate_tokens

LEDGER_VERSION = 1

# Category order is also the display order of the composition bar.
CATEGORIES = (
    ("instructions", "系统指令"),
    ("persona", "角色设定"),
    ("tools", "工具定义"),
    ("profile", "用户画像"),
    ("checkpoint", "上下文检查点"),
    ("history", "恢复历史"),
    ("environment", "环境包"),
    ("memory", "记忆包"),
    ("reference", "本轮参考包"),
    ("user", "用户消息"),
    ("assistant", "助手回复"),
    ("tool_call", "工具调用"),
    ("tool_result", "工具结果"),
    ("notification", "任务通知"),
    ("system_other", "其他系统消息"),
)
CATEGORY_LABELS = dict(CATEGORIES)

SURFACE_TYPES = frozenset({
    "system/message", "user/message", "assistant/message",
    "tool/call", "tool/result", "request/header",
})
PREVIEW_CHARS = 160
_REFERENCE_START = "<boxagent_query_reference>\n"
_REFERENCE_END = "\n</boxagent_query_reference>"
_REFERENCE_FIELDS = ("memory", "environment", "intent", "screen", "game")


@dataclass(frozen=True)
class LedgerEvent:
    seq: int
    type: str
    time: float
    data: dict[str, Any] = field(default_factory=dict)

    def payload(self) -> dict[str, Any]:
        return {"type": self.type, "seq": self.seq, "time": self.time,
                "data": self.data}

    @classmethod
    def from_payload(cls, value: dict[str, Any]) -> Self:
        if not isinstance(value, dict) or not isinstance(value.get("type"), str):
            raise ValueError("Context Ledger 记录缺少 type")
        seq = value.get("seq")
        if not isinstance(seq, int) or seq < 1:
            raise ValueError("Context Ledger 记录缺少有效 seq")
        return cls(seq=seq, type=value["type"], time=float(value.get("time") or 0),
                   data=dict(value.get("data") or {}))


def distribute_percent(values: Sequence[int], *, digits: int = 1) -> list[float]:
    """Largest-remainder rounding so the shares always sum to exactly 100."""
    total = sum(values)
    if total <= 0:
        return [0.0 for _ in values]
    scale = 10 ** digits
    exact = [value * 100 * scale / total for value in values]
    floors = [int(item) for item in exact]
    remainder = 100 * scale - sum(floors)
    order = sorted(range(len(values)), key=lambda index: exact[index] - floors[index],
                   reverse=True)
    for index in order[:remainder]:
        floors[index] += 1
    return [item / scale for item in floors]


class _Entry(TypedDict):
    seq: int
    type: str
    time: float
    category: str
    label: str
    role: str
    chars: int
    tokens: int
    preview: str


class _CompositionRow(TypedDict):
    key: str
    label: str
    count: int
    chars: int
    tokens: int
    percent: float


class _ReferencePart(TypedDict):
    category: str
    tokens: int
    preview: str


class _ReferencePacket(TypedDict):
    entry: _Entry
    parts: list[_ReferencePart]


@dataclass
class _Turn:
    channel: str
    started_at: float
    user: str = ""
    environment_count: int = 0
    memory: dict[str, Any] | None = None
    memory_recorded_at: float | None = None
    response_created_at: float | None = None
    assistant_at: float | None = None
    tool_calls: list[str] = field(default_factory=list)


class _TurnMemory(TypedDict):
    status: str
    ms: int | float | None
    chars: int
    late: bool


class _TurnRow(TypedDict):
    index: int
    channel: str
    started_at: float
    user: str
    environment_count: int
    memory: _TurnMemory | None
    response_ms: int | None
    assistant_ms: int | None
    tool_calls: list[str]


class _RequestRow(TypedDict):
    seq: int
    time: float
    entries: list[int]
    added: list[int]
    removed: list[int]
    estimated: bool


def _preview(content: str) -> str:
    preview = content.replace("\n", " ").strip()
    return preview if len(preview) <= PREVIEW_CHARS else preview[:PREVIEW_CHARS] + "…"


def reference_fields(content: str) -> dict[str, object]:
    """Read the host's optional sections from a recorded reference item."""
    if content.startswith("<boxagent_culture_reference>"):
        content = content.partition("</boxagent_culture_reference>")[2].lstrip()
    if not content.startswith(_REFERENCE_START) or not content.endswith(_REFERENCE_END):
        return {}
    _, separator, body = content[len(_REFERENCE_START):-len(_REFERENCE_END)].partition("\n")
    if not separator:
        return {}
    try:
        payload: object = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return {
        key: value for key in _REFERENCE_FIELDS if (value := payload.get(key))
        and isinstance(value, dict if key == "intent" else str)
    }


def _entry(event: LedgerEvent) -> _Entry:
    category = event.data.get("category") or "system_other"
    return {
        "seq": event.seq,
        "type": event.type,
        "time": event.time,
        "category": category,
        "label": CATEGORY_LABELS.get(category, category),
        "role": event.data.get("role", ""),
        "chars": int(event.data.get("chars") or 0),
        "tokens": int(event.data.get("tokens") or 0),
        "preview": _preview(str(event.data.get("content") or "")),
    }


def _reference_packets(events: Iterable[LedgerEvent]) -> dict[int, _ReferencePacket]:
    packets: dict[int, _ReferencePacket] = {}
    for event in events:
        if event.type != "system/message" or event.data.get("category") not in {
            "reference", "system_other",
        }:
            continue
        fields = reference_fields(str(event.data.get("content") or ""))
        if not fields:
            continue
        parts: list[_ReferencePart] = []
        for key, value in fields.items():
            encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            parts.append({
                "category": key, "tokens": estimate_tokens(encoded),
                "preview": _preview(value if isinstance(value, str) else encoded),
            })
        entry = _entry(event)
        if sum(part["tokens"] for part in parts) <= entry["tokens"]:
            packets[event.seq] = {"entry": entry, "parts": parts}
    return packets


def _composition(entries: Sequence[_Entry]) -> list[_CompositionRow]:
    rows: list[_CompositionRow] = []
    for key, label in CATEGORIES:
        selected = [item for item in entries if item["category"] == key]
        rows.append({
            "key": key, "label": label, "count": len(selected),
            "chars": sum(item["chars"] for item in selected),
            "tokens": sum(item["tokens"] for item in selected),
            "percent": 0.0,
        })
    for row, percent in zip(
        rows, distribute_percent([row["tokens"] for row in rows]), strict=True
    ):
        row["percent"] = percent
    return rows


def _turns(events: Iterable[LedgerEvent]) -> list[_TurnRow]:
    """Fold lifecycle facts into per-turn latency rows."""
    turns: list[_Turn] = []
    current: _Turn | None = None

    for event in events:
        data = event.data
        category = data.get("category")
        if event.type == "turn/start":
            current = _Turn(channel=data.get("channel") or "text", started_at=event.time)
            turns.append(current)
        elif current is None:
            continue
        elif event.type == "user/message" and category == "user":
            current.user = str(data.get("content") or "")[:80]
        elif event.type == "system/message" and category == "environment":
            current.environment_count += 1
        elif event.type == "turn/prepare":
            current.memory = dict(data.get("memory") or {})
            current.memory_recorded_at = event.time
        elif event.type == "response/created" and current.response_created_at is None:
            current.response_created_at = event.time
        elif event.type == "assistant/message" and current.assistant_at is None:
            current.assistant_at = event.time
        elif event.type == "tool/call":
            current.tool_calls.append(str(data.get("name") or ""))

    rows: list[_TurnRow] = []
    for index, turn in enumerate(turns, start=1):
        def elapsed(moment: float | None, origin: float = turn.started_at) -> int | None:
            return None if moment is None else round((moment - origin) * 1000)
        memory = turn.memory
        memory_row: _TurnMemory | None = None
        if memory is not None:
            injected_at = turn.memory_recorded_at
            memory_row = {
                "status": memory.get("status", ""),
                "ms": memory.get("ms"),
                "chars": memory.get("chars", 0),
                # A packet appended after the provider created the response
                # cannot influence that response.
                "late": (turn.response_created_at is not None
                         and injected_at is not None
                         and injected_at > turn.response_created_at),
            }
        rows.append({
            "index": index, "channel": turn.channel,
            "started_at": turn.started_at, "user": turn.user,
            "environment_count": turn.environment_count,
            "memory": memory_row,
            "response_ms": elapsed(turn.response_created_at),
            "assistant_ms": elapsed(turn.assistant_at),
            "tool_calls": turn.tool_calls,
        })
    return rows


def project_context(session_id: str, events: Iterable[LedgerEvent]) -> dict[str, Any]:
    """Return the current composition and the full per-turn timeline."""
    ordered = sorted(events, key=lambda item: item.seq)
    rebuilds = [item for item in ordered if item.type == "context/rebuild"]
    start = rebuilds[-1].seq if rebuilds else 0
    current = [item for item in ordered if item.seq >= start]
    bound: dict[str, int] = {}
    expired: set[int] = set()
    deleted: set[int] = set()
    for item in current:
        if item.type == "context/bound":
            match = next((e for e in reversed(current)
                          if e.seq < item.seq and e.type in SURFACE_TYPES
                          and e.data.get("content") == item.data.get("content")), None)
            if match:
                bound[item.data["item_id"]] = match.seq
        elif item.type in {"context/expired", "context/deleted"}:
            item_id = item.data.get("item_id")
            seq = bound.get(item_id) if isinstance(item_id, str) else None
            if seq is not None:
                (expired if item.type == "context/expired" else deleted).add(seq)
    entries = [_entry(item) for item in current if item.type in SURFACE_TYPES
               and item.seq not in expired | deleted]
    provider_entries = [_entry(item) for item in current if item.type in SURFACE_TYPES
                        and item.seq not in deleted]
    requests: list[_RequestRow] = []
    active: list[int] = []
    previous: list[int] = []
    for item in current:
        if item.type in SURFACE_TYPES:
            active.append(item.seq)
        elif item.type == "context/expired":
            item_id = item.data.get("item_id")
            remove = bound.get(item_id) if isinstance(item_id, str) else None
            active = [seq for seq in active if seq != remove]
        elif item.type == "response/requested":
            requests.append({"seq": item.seq, "time": item.time, "entries": list(active),
                             "added": [seq for seq in active if seq not in previous],
                             "removed": [seq for seq in previous if seq not in active],
                             "estimated": True})
            previous = list(active)
    composition = _composition(entries)
    total_tokens = sum(row["tokens"] for row in composition)
    total_chars = sum(row["chars"] for row in composition)
    header = rebuilds[-1].data if rebuilds else {}
    counts = {row["key"]: row["count"] for row in composition}
    return {
        "schema_version": LEDGER_VERSION,
        "session_id": session_id,
        "runtime": header.get("runtime", ""),
        "model": header.get("model", ""),
        "generation": len(rebuilds),
        "generation_started_at": rebuilds[-1].time if rebuilds else None,
        "event_count": len(ordered),
        "totals": {"chars": total_chars, "tokens": total_tokens,
                   "entries": len(entries)},
        "composition": composition,
        "entries": entries,
        "provider_entries": provider_entries,
        "reference_packets": _reference_packets(current),
        "requests": requests,
        "expired_count": len(expired),
        "delete_ack_count": len(deleted),
        "turns": _turns(current),
        "all_turn_count": len(_turns(ordered)),
        "accumulation": {
            "environment": counts.get("environment", 0),
            "memory": counts.get("memory", 0),
        },
    }
