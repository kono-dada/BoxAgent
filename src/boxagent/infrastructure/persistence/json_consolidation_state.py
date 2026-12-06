"""Atomic, text-free checkpoint for the session consolidation scheduler."""

import asyncio
import json
import math
import os
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from tempfile import NamedTemporaryFile

from boxagent.domain.memory.consolidation import ConsolidationRecord
from boxagent.infrastructure.memory.jev_mem.core.claim_store import sync_directory


def _record(raw: object) -> ConsolidationRecord:
    if not isinstance(raw, dict):
        raise ValueError("Invalid consolidation record")

    def text(key: str) -> str:
        value: object = raw[key]
        if not isinstance(value, str):
            raise ValueError("Invalid consolidation record field")
        return value

    scope, session_id = text("scope"), text("session_id")
    signatures: object = raw["source_signatures"]
    revision: object = raw["revision"]
    at: object = raw["consolidated_at"]
    if (not scope or not session_id or not isinstance(signatures, list)
            or any(not isinstance(value, str) or len(value) != 64 for value in signatures)
            or (revision is not None and (not isinstance(revision, int) or revision < 0))
            or (at is not None and (not isinstance(at, int | float) or not math.isfinite(at)))):
        raise ValueError("Invalid consolidation record")
    return ConsolidationRecord(
        scope, session_id, text("extractor_model"), text("prompt_version"),
        tuple(signatures), revision, at, text("error"),
    )


class JsonConsolidationStateStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    async def load(self) -> list[ConsolidationRecord]:
        return await asyncio.to_thread(self._load)

    def _load(self) -> list[ConsolidationRecord]:
        try:
            raw: object = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        if not isinstance(raw, dict) or raw.get("version") != 1:
            raise ValueError("Unknown consolidation ledger schema")
        records: object = raw.get("sessions")
        if not isinstance(records, list):
            raise ValueError("Invalid consolidation ledger")
        return [_record(row) for row in records]

    async def save(self, records: Sequence[ConsolidationRecord]) -> None:
        await asyncio.to_thread(self._save, records)

    def _save(self, records: Sequence[ConsolidationRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                prefix=".consolidation-", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                json.dump({"version": 1, "sessions": [asdict(row) for row in records]}, stream)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(temporary, self.path)
                sync_directory(self.path.parent)
            finally:
                temporary.unlink(missing_ok=True)
