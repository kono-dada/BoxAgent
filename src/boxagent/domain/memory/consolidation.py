"""Session consolidation values and the ports used by the background job."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, TypedDict


@dataclass(frozen=True)
class SessionTurn:
    source_id: str
    session_id: str
    speaker: str
    timestamp: str
    text: str
    dia_id: str = ""
    source_event_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConsolidationPlan:
    scope: str
    session_id: str
    turn_entities: dict[str, list[str]]
    claims: list[dict[str, object]]
    cards: list[dict[str, object]]


class ConsolidationSummary(TypedDict):
    turns_updated: int
    links_created: int
    claims_upserted: int
    cards_upserted: int
    revision: int


class SessionExtractor(Protocol):
    def extract_session(
        self, turns: Sequence[SessionTurn], *, scope: str, session_id: str
    ) -> ConsolidationPlan: ...


class AssistantReplySessionExtractor(SessionExtractor, Protocol):
    def extract_session(
        self, turns: Sequence[SessionTurn], *, scope: str, session_id: str,
        assistant_replies: Mapping[str, str] | None = None,
    ) -> ConsolidationPlan: ...


class ConsolidationDeferred(RuntimeError):
    """The worker has foreground work or is in its query cooldown."""


class ConsolidationBackend(Protocol):
    def consolidation_available(self) -> bool: ...

    async def session_turns(self, scope: str, session_id: str) -> list[SessionTurn]: ...

    async def consolidate_session(
        self, plan: ConsolidationPlan, turns: Sequence[SessionTurn], *, idle_only: bool = False
    ) -> ConsolidationSummary: ...


@dataclass(frozen=True)
class ConsolidationRecord:
    scope: str
    session_id: str
    extractor_model: str = ""
    prompt_version: str = ""
    source_signatures: tuple[str, ...] = ()
    revision: int | None = None
    consolidated_at: float | None = None
    error: str = ""


class ConsolidationStateStore(Protocol):
    async def load(self) -> list[ConsolidationRecord]: ...
    async def save(self, records: Sequence[ConsolidationRecord]) -> None: ...
