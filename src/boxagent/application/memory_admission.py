"""Bounded, redacted history for automatic long-term memory admission."""

import asyncio
import json
import math
import os
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Literal, TypedDict

from boxagent.domain.memory.policy import redact_memory_source

type AdmissionStatus = Literal["admitted", "rejected"]


type AdmissionRole = Literal["user", "assistant", "task"]


class AdmissionRecord(TypedDict):
    role: AdmissionRole
    job_id: str
    status: AdmissionStatus
    occurred_at: float
    session_id: str
    source_event_id: str
    memory_id: str
    content: str
    score: float | None
    reason: str
    signals: dict[str, float]


type AdmissionListener = Callable[[AdmissionRecord], None]

_LIMIT = 100
_SIGNALS = ("recallable_evidence", "one_off_request", "current_only", "redundancy",
            "factual_evidence", "grounded", "future_utility", "substantive",
    "chitchat", "uncertain")


def admission_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def admission_signals(value: object) -> dict[str, float]:
    if not isinstance(value, dict):
        return {}
    return {
        key: number for key in _SIGNALS
        if (number := admission_number(value.get(key))) is not None
    }


def admission_role(value: object) -> AdmissionRole:
    if value == "assistant":
        return "assistant"
    if value == "task":
        return "task"
    return "user"


def sanitize_admission(record: AdmissionRecord) -> AdmissionRecord:
    return {
        "job_id": redact_memory_source(record["job_id"])[:200],
        "status": record["status"],
        "role": admission_role(record.get("role")),
        "occurred_at": record["occurred_at"],
        "session_id": redact_memory_source(record["session_id"])[:200],
        "source_event_id": redact_memory_source(record["source_event_id"])[:200],
        "memory_id": redact_memory_source(record["memory_id"])[:200],
        "content": ("[已拦截敏感信息]" if record["reason"] == "secret"
                    else redact_memory_source(record["content"])[:300]),
        "score": admission_number(record["score"]),
        "reason": redact_memory_source(record["reason"])[:100],
        "signals": admission_signals(record["signals"]),
    }


def _read_record(value: object) -> AdmissionRecord | None:
    if not isinstance(value, dict):
        return None
    status, when = value.get("status"), admission_number(value.get("occurred_at"))
    if (status not in ("admitted", "rejected") or when is None
            or any(not isinstance(value.get(key), str) for key in (
                "job_id", "session_id", "source_event_id", "memory_id", "content", "reason",
            )) or not value["job_id"]):
        return None
    return sanitize_admission({
        "job_id": value["job_id"], "status": status, "occurred_at": when,
        "role": admission_role(value.get("role")),
        "session_id": value["session_id"], "source_event_id": value["source_event_id"],
        "memory_id": value["memory_id"], "content": value["content"], "reason": value["reason"],
        "score": admission_number(value.get("score")),
        "signals": admission_signals(value.get("signals")),
    })


def _newest(records: Iterable[AdmissionRecord], limit: int = _LIMIT) -> list[AdmissionRecord]:
    return sorted(records, key=lambda row: (row["occurred_at"], row["job_id"]),
                  reverse=True)[:max(0, min(limit, _LIMIT))]


class JsonAdmissionHistoryStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()

    def _read(self) -> list[AdmissionRecord]:
        try:
            payload: object = json.loads(self.path.read_text(encoding="utf-8"))
            if (not isinstance(payload, dict) or payload.get("schema_version") != 1
                    or not isinstance(payload.get("records"), list)):
                return []
            return [record for row in payload["records"] if (record := _read_record(row))]
        except (OSError, ValueError, RecursionError):
            return []

    def _write(self, record: AdmissionRecord) -> AdmissionRecord:
        rows = {row["job_id"]: row for row in self._read()}
        rows[record["job_id"]] = record
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp",
            mode="w", encoding="utf-8", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            try:
                json.dump({"schema_version": 1, "records": _newest(rows.values())},
                          stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
        return record

    async def upsert(self, record: AdmissionRecord) -> AdmissionRecord:
        async with self._lock:
            return await asyncio.to_thread(self._write, sanitize_admission(record))

    async def list(self, *, limit: int = _LIMIT) -> list[AdmissionRecord]:
        async with self._lock:
            return _newest(await asyncio.to_thread(self._read), limit)
