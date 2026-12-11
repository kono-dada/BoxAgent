"""Versioned, source-indexed claims and cards for session consolidation."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypedDict, TypeGuard

from .keyword_enrichment import KeywordEnricher

SINGLE_VALUED_PREDICATES = frozenset(
    {
        "residence",
        "nickname",
        "workplace",
        "preferred_editor",
        "drink_preference",
    }
)

Polarity = Literal["positive", "negative"]
ClaimStatus = Literal["active", "superseded", "retracted"]


@dataclass(frozen=True)
class TemporalClaim:
    claim_id: str
    scope: str
    subject: str
    predicate: str
    value: str
    qualifiers: tuple[str, ...] = ()
    polarity: Polarity = "positive"
    status: ClaimStatus = "active"
    valid_from: str = ""
    valid_until: str = ""
    recorded_at: str = ""
    source_ids: tuple[str, ...] = ()
    supersedes: str | None = None
    superseded_by: str | None = None


@dataclass(frozen=True)
class TopicCardRecord:
    card_id: str
    scope: str
    session_id: str
    date: str
    topic: str
    person: str
    summary: str
    entities: tuple[str, ...]
    source_ids: tuple[str, ...]
    recorded_at: str = ""


type StructuredRecord = TemporalClaim | TopicCardRecord


def is_polarity(value: object) -> TypeGuard[Polarity]:
    return value in ("positive", "negative")


def _is_claim_status(value: object) -> TypeGuard[ClaimStatus]:
    return value in ("active", "superseded", "retracted")


class ForgetResult(TypedDict):
    removed_claims: list[str]
    removed_cards: list[str]


def timestamp(value: str) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def stable_id(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def compact(value: str) -> str:
    return " ".join(value.split())


def json_object(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError("Expected a JSON object")
    return dict(value)


def string_list(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(
        dict.fromkeys(item.strip() for item in value if isinstance(item, str) and item.strip())
    )


def text_field(row: Mapping[str, object], key: str, default: str = "") -> str:
    value = row.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"Expected a string for {key}")
    return value.strip()


def _claim_from_json(value: object) -> TemporalClaim:
    row = json_object(value)
    polarity = text_field(row, "polarity", "positive")
    status = text_field(row, "status", "active")
    if not is_polarity(polarity) or not _is_claim_status(status):
        raise ValueError("Invalid claim polarity or status")
    return TemporalClaim(
        claim_id=text_field(row, "claim_id"),
        scope=text_field(row, "scope"),
        subject=text_field(row, "subject"),
        predicate=text_field(row, "predicate"),
        value=text_field(row, "value"),
        qualifiers=string_list(row.get("qualifiers")),
        polarity=polarity,
        status=status,
        valid_from=text_field(row, "valid_from"),
        valid_until=text_field(row, "valid_until"),
        recorded_at=text_field(row, "recorded_at"),
        source_ids=string_list(row.get("source_ids")),
        supersedes=text_field(row, "supersedes") if row.get("supersedes") is not None else None,
        superseded_by=text_field(row, "superseded_by")
        if row.get("superseded_by") is not None
        else None,
    )


def _card_from_json(value: object) -> TopicCardRecord:
    row = json_object(value)
    return TopicCardRecord(
        card_id=text_field(row, "card_id"),
        scope=text_field(row, "scope"),
        session_id=text_field(row, "session_id"),
        date=text_field(row, "date"),
        topic=text_field(row, "topic"),
        person=text_field(row, "person"),
        summary=text_field(row, "summary"),
        entities=string_list(row.get("entities")),
        source_ids=string_list(row.get("source_ids")),
        recorded_at=text_field(row, "recorded_at"),
    )


def sync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


_PREDICATE_ALIASES = {
    "residence": "live lived address home 住在 搬到 住址",
    "workplace": "work employer company 就职 公司",
    "occupation": "job work career 工作 职业",
    "nickname": "name called nickname 名字 称呼 叫我",
    "preferred_editor": "editor IDE 编辑器",
    "preferred_device": "computer laptop device 电脑 设备",
    "framework": "framework backend web 框架 后端",
    "device": "computer laptop device camera keyboard 电脑 设备 相机 键盘",
    "drink_preference": "drink beverage 喝 饮料",
    "diet": "eat food allergies 饮食 过敏",
    "relationship_status": (
        "single married dating divorced engaged spouse partner 婚恋 单身 已婚 结婚 恋爱 伴侣"
    ),
    "pet": "pet pets cat cats dog dogs animal 宠物 猫 狗",
    "hobby": "hobby hobbies pastime interest spare time 爱好 兴趣 业余",
    "activity": "activity activities trip travel event outing attend participated 活动 旅行 出游 参加",
    "family": "family kid kids child children son daughter parent parents mother father 家人 孩子 父母",
}


def _lexical_terms(enricher: KeywordEnricher, text: str) -> set[str]:
    return set(enricher.extract_keywords(text.replace("_", " "), max_keywords=32))


def _mentions(question: str, terms: set[str], name: str) -> bool:
    name = name.casefold()
    if not name:
        return False
    if name.isascii():
        return name in terms or re.search(rf"\b{re.escape(name)}\b", question) is not None
    return name in question


def structured_retrieval_text(record: StructuredRecord) -> tuple[str, str, str]:
    """Return the person, semantic text and lexical aliases for a readable record."""
    if isinstance(record, TemporalClaim):
        text = " ".join((record.predicate.replace("_", " "), record.value, *record.qualifiers))
        return record.subject, text, _PREDICATE_ALIASES.get(record.predicate, "")
    return record.person, " ".join((record.topic, record.summary, *record.entities)), ""


class ClaimCardStore:
    schema_version = 1

    def __init__(self, path: Path) -> None:
        self.path = path
        self.revision = 0
        self.claims: dict[str, TemporalClaim] = {}
        self.cards: dict[str, TopicCardRecord] = {}
        self.source_to_claims: dict[str, set[str]] = {}
        self.source_to_cards: dict[str, set[str]] = {}
        self._batching = False
        self._keywords = KeywordEnricher()
        if path.is_file():
            self._load()

    def has_entries(self) -> bool:
        return bool(self.claims or self.cards)

    def _load(self) -> None:
        raw = json_object(json.loads(self.path.read_text(encoding="utf-8")))
        revision = raw.get("revision")
        if (
            raw.get("schema_version") != self.schema_version
            or type(revision) is not int
            or revision < 0
        ):
            raise ValueError("Unsupported claims and cards snapshot")
        self.claims = {
            claim.claim_id: claim
            for item in json_object(raw.get("claims")).values()
            if (claim := _claim_from_json(item)).source_ids
        }
        self.cards = {
            card.card_id: card
            for item in json_object(raw.get("cards")).values()
            if (card := _card_from_json(item)).source_ids
        }
        self.revision = revision
        self._index_sources()

    def _index_sources(self) -> None:
        self.source_to_claims = {}
        self.source_to_cards = {}
        for key, claim in self.claims.items():
            for source in claim.source_ids:
                self.source_to_claims.setdefault(source, set()).add(key)
        for key, card in self.cards.items():
            for source in card.source_ids:
                self.source_to_cards.setdefault(source, set()).add(key)

    def save(self, path: Path | None = None) -> None:
        destination = path if path is not None else self.path
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=destination.parent,
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            try:
                json.dump(
                    {
                        "schema_version": self.schema_version,
                        "revision": self.revision,
                        "claims": {key: asdict(claim) for key, claim in self.claims.items()},
                        "cards": {key: asdict(card) for key, card in self.cards.items()},
                    },
                    stream,
                    ensure_ascii=False,
                    indent=2,
                )
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(temporary, destination)
                sync_directory(destination.parent)
            finally:
                temporary.unlink(missing_ok=True)

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Hold updates in memory so the caller can commit all views together."""
        if self._batching:
            raise RuntimeError("Nested claim transactions are unsupported")
        before = (self.claims, self.cards, self.revision)
        self._batching = True
        try:
            yield
        except BaseException:
            self.claims, self.cards, self.revision = before
            self._index_sources()
            raise
        finally:
            self._batching = False

    def _update(
        self,
        claims: dict[str, TemporalClaim],
        cards: dict[str, TopicCardRecord],
    ) -> None:
        if claims == self.claims and cards == self.cards:
            return
        before = (self.claims, self.cards, self.revision)
        self.claims, self.cards = claims, cards
        self.revision += 1
        try:
            if not self._batching:
                self.save()
        except BaseException:
            self.claims, self.cards, self.revision = before
            raise
        self._index_sources()

    def upsert_claim(
        self,
        *,
        scope: str = "default",
        subject: str,
        predicate: str,
        value: str,
        qualifiers: Sequence[str] = (),
        polarity: Polarity = "positive",
        valid_from: str = "",
        recorded_at: str = "",
        source_ids: Sequence[str],
        replaces: bool = False,
    ) -> TemporalClaim:
        scope, subject, value = compact(scope) or "default", compact(subject), compact(value)
        predicate = compact(predicate).lower().replace(" ", "_")
        sources = tuple(dict.fromkeys(item.strip() for item in source_ids if item.strip()))
        if not subject or not predicate or not value or not sources:
            raise ValueError("A claim needs a subject, predicate, value and source evidence")
        if polarity not in ("positive", "negative"):
            raise ValueError("Invalid claim polarity")
        valid_from = valid_from.strip()
        effective = timestamp(valid_from)
        recorded = recorded_at.strip() or datetime.now(UTC).isoformat()
        timestamp(recorded)
        claim_id = stable_id(scope, subject.lower(), predicate, value.lower(), polarity)
        prior = self.claims.get(claim_id)
        claims = self.claims.copy()
        if prior is not None:
            ended = timestamp(prior.valid_until)
            renewed = (
                prior.status != "active"
                and effective is not None
                and ended is not None
                and effective > ended
                and bool(set(sources) - set(prior.source_ids))
            )
            if not renewed:
                claim = replace(
                    prior, source_ids=tuple(dict.fromkeys((*prior.source_ids, *sources)))
                )
                claims[claim_id] = claim
                self._update(claims, self.cards)
                return claim
            # A later, independently supported assertion starts a new interval for this ID.
            for key, item in self.claims.items():
                if item.superseded_by == claim_id:
                    claims[key] = replace(item, superseded_by=None)
        claim = TemporalClaim(
            claim_id,
            scope,
            subject,
            predicate,
            value,
            tuple(dict.fromkeys(qualifiers)),
            polarity,
            valid_from=valid_from,
            recorded_at=recorded,
            source_ids=sources,
        )
        conflicts = [
            other
            for other in claims.values()
            if other.status == "active"
            and other.claim_id != claim_id
            and other.scope == scope
            and other.subject.lower() == subject.lower()
            and other.predicate == predicate
            and (
                replaces
                or predicate in SINGLE_VALUED_PREDICATES
                or (other.value.lower() == value.lower() and other.polarity != polarity)
            )
        ]
        newer = [
            (start, other)
            for other in conflicts
            if effective is not None
            and (start := timestamp(other.valid_from)) is not None
            and start > effective
        ]
        if newer:
            _, successor = min(newer, key=lambda entry: (entry[0], entry[1].claim_id))
            claim = replace(
                claim,
                status="superseded",
                valid_until=successor.valid_from,
                superseded_by=successor.claim_id,
            )
        else:
            for other in conflicts:
                claims[other.claim_id] = replace(
                    other,
                    status="superseded",
                    valid_until=valid_from or recorded,
                    superseded_by=claim_id,
                )
            if conflicts:
                claim = replace(claim, supersedes=conflicts[-1].claim_id)
        claims[claim_id] = claim
        self._update(claims, self.cards)
        return claim

    def upsert_topic_card(
        self,
        *,
        scope: str = "default",
        session_id: str,
        date: str = "",
        topic: str,
        person: str,
        summary: str,
        entities: Sequence[str] = (),
        source_ids: Sequence[str],
        recorded_at: str = "",
    ) -> TopicCardRecord:
        scope, session_id = compact(scope) or "default", compact(session_id)
        topic, person, summary = compact(topic), compact(person), compact(summary)
        sources = tuple(dict.fromkeys(item.strip() for item in source_ids if item.strip()))
        if not session_id or not topic or not person or not summary or not sources:
            raise ValueError("A card needs a session, topic, person, summary and source evidence")
        card_id = stable_id(scope, session_id, person.lower(), topic.lower())
        prior = self.cards.get(card_id)
        combined_entities = (*prior.entities, *entities) if prior else tuple(entities)
        display: dict[str, str] = {}
        for item in combined_entities:
            if cleaned := compact(item):
                display.setdefault(cleaned.casefold(), cleaned)
        card = TopicCardRecord(
            card_id,
            scope,
            session_id,
            date.strip() or (prior.date if prior else ""),
            prior.topic if prior else topic,
            prior.person if prior else person,
            summary,
            tuple(display.values()),
            tuple(dict.fromkeys((*(prior.source_ids if prior else ()), *sources))),
            prior.recorded_at if prior else (recorded_at.strip() or datetime.now(UTC).isoformat()),
        )
        cards = {**self.cards, card_id: card}
        self._update(self.claims, cards)
        return card

    def replace_session_topic_cards(
        self, *, scope: str, session_id: str, cards: Sequence[Mapping[str, object]],
        recorded_at: str = "",
    ) -> list[TopicCardRecord]:
        scope, session_id = compact(scope) or "default", compact(session_id)
        if not session_id:
            raise ValueError("A card needs a session")
        fallback = recorded_at.strip() or datetime.now(UTC).isoformat()
        incoming: dict[str, TopicCardRecord] = {}
        for row in cards:
            topic, person, summary = (
                compact(text_field(row, field)) for field in ("topic", "person", "summary")
            )
            sources = string_list(row.get("source_ids"))
            if not topic or not person or not summary or not sources:
                raise ValueError("A card needs a topic, person, summary and source evidence")
            card_id = stable_id(scope, session_id, person.lower(), topic.lower())
            prior = self.cards.get(card_id)
            previous = incoming.get(card_id)
            entities: dict[str, str] = {}
            for item in (
                *(previous.entities if previous else ()), *string_list(row.get("entities")),
            ):
                cleaned = compact(item)
                entities.setdefault(cleaned.casefold(), cleaned)
            incoming[card_id] = TopicCardRecord(
                card_id, scope, session_id, text_field(row, "date"), topic, person, summary,
                tuple(entities.values()),
                tuple(dict.fromkeys((*(previous.source_ids if previous else ()), *sources))),
                prior.recorded_at if prior else fallback,
            )
        next_cards = {
            key: card for key, card in self.cards.items()
            if (card.scope, card.session_id) != (scope, session_id)
        }
        next_cards.update(incoming)
        self._update(self.claims, next_cards)
        return list(incoming.values())

    def readable_records(
        self, scope: str, *, include_historical: bool,
    ) -> tuple[StructuredRecord, ...]:
        claims = (
            row for row in self.claims.values()
            if row.scope == scope and (row.status == "active" or include_historical)
        )
        return (*claims, *(row for row in self.cards.values() if row.scope == scope))

    def lexical_terms(self, text: str) -> set[str]:
        return _lexical_terms(self._keywords, text)

    def query_claims(
        self,
        question: str,
        *,
        scope: str | None = None,
        include_historical: bool = False,
        limit: int = 8,
        eligible: Callable[[TemporalClaim], bool] | None = None,
        require_topical_match: bool = False,
    ) -> list[TemporalClaim]:
        terms = _lexical_terms(self._keywords, question)
        cleaned = compact(question).casefold()
        ranked: list[tuple[int, TemporalClaim]] = []
        for claim in self.claims.values():
            if (
                (scope is not None and claim.scope != scope)
                or (not include_historical and claim.status != "active")
                or (eligible is not None and not eligible(claim))
            ):
                continue
            predicate_terms = f"{claim.predicate} {_PREDICATE_ALIASES.get(claim.predicate, '')}"
            predicate_matches = terms & _lexical_terms(self._keywords, predicate_terms)
            value_matches = terms & _lexical_terms(self._keywords, claim.value)
            topical_score = 2 * len(predicate_matches) + len(value_matches)
            if require_topical_match:
                non_subject_terms = terms - _lexical_terms(self._keywords, claim.subject)
                if non_subject_terms and not (
                    non_subject_terms & (
                        predicate_matches | value_matches
                        | _lexical_terms(self._keywords, " ".join(claim.qualifiers))
                    )
                ):
                    continue
            score = topical_score + 2 * _mentions(cleaned, terms, claim.subject)
            if score:
                ranked.append((score, claim))
        ranked.sort(
            key=lambda row: (row[0], row[1].status == "active", row[1].recorded_at), reverse=True
        )
        return [claim for _, claim in ranked[: max(0, limit)]]

    def query_topic_cards(
        self,
        question: str,
        *,
        scope: str | None = None,
        limit: int = 6,
        eligible: Callable[[TopicCardRecord], bool] | None = None,
        require_topical_match: bool = False,
    ) -> list[TopicCardRecord]:
        terms = _lexical_terms(self._keywords, question)
        cleaned = compact(question).casefold()
        ranked: list[tuple[int, TopicCardRecord]] = []
        for card in self.cards.values():
            if (scope is not None and card.scope != scope) or (
                eligible is not None and not eligible(card)
            ):
                continue
            topic_matches = terms & _lexical_terms(self._keywords, card.topic)
            summary_matches = terms & _lexical_terms(self._keywords, card.summary)
            entity_matches = terms & _lexical_terms(self._keywords, " ".join(card.entities))
            topical_score = 3 * len(topic_matches) + len(summary_matches) + 2 * len(entity_matches)
            if require_topical_match:
                non_person_terms = terms - _lexical_terms(self._keywords, card.person)
                if non_person_terms and not (
                    non_person_terms & (topic_matches | summary_matches | entity_matches)
                ):
                    continue
            score = topical_score + 2 * _mentions(cleaned, terms, card.person)
            if score:
                ranked.append((score, card))
        ranked.sort(key=lambda row: (row[0], row[1].date, row[1].recorded_at), reverse=True)
        return [card for _, card in ranked[: max(0, limit)]]

    def forget_source(self, source_id: str, *, scope: str | None = None) -> ForgetResult:
        removed: ForgetResult = {"removed_claims": [], "removed_cards": []}
        claims, cards = self.claims.copy(), self.cards.copy()
        for key in sorted(self.source_to_claims.get(source_id, ())):
            claim = claims[key]
            if scope is not None and claim.scope != scope:
                continue
            sources = tuple(source for source in claim.source_ids if source != source_id)
            if sources:
                claims[key] = replace(claim, source_ids=sources)
            else:
                del claims[key]
                removed["removed_claims"].append(key)
        if removed["removed_claims"]:
            self._clear_missing_claim_links(claims)
        for key in sorted(self.source_to_cards.get(source_id, ())):
            card = cards[key]
            if scope is not None and card.scope != scope:
                continue
            sources = tuple(source for source in card.source_ids if source != source_id)
            if sources:
                cards[key] = replace(card, source_ids=sources)
            else:
                del cards[key]
                removed["removed_cards"].append(key)
        self._update(claims, cards)
        return removed


    @staticmethod
    def _clear_missing_claim_links(claims: dict[str, TemporalClaim]) -> None:
        for key, claim in claims.items():
            supersedes = claim.supersedes if claim.supersedes in claims else None
            superseded_by = claim.superseded_by if claim.superseded_by in claims else None
            if (supersedes, superseded_by) != (claim.supersedes, claim.superseded_by):
                claims[key] = replace(claim, supersedes=supersedes, superseded_by=superseded_by)

    def prune_unbacked(self, has_source: Callable[[str, str], bool]) -> ForgetResult:
        claims = {key: claim for key, claim in self.claims.items()
                  if any(has_source(claim.scope, source) for source in claim.source_ids)}
        cards = {key: card for key, card in self.cards.items()
                 if any(has_source(card.scope, source) for source in card.source_ids)}
        removed: ForgetResult = {
            "removed_claims": sorted(self.claims.keys() - claims.keys()),
            "removed_cards": sorted(self.cards.keys() - cards.keys()),
        }
        self._clear_missing_claim_links(claims)
        self._update(claims, cards)
        return removed
