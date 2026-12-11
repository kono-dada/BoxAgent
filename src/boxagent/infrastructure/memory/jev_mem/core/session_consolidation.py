"""Validate session extraction against live turns and atomically publish its effects."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, TypedDict

from boxagent.domain.memory.consolidation import (
    ConsolidationPlan as ConsolidationPlan,
)
from boxagent.domain.memory.consolidation import (
    ConsolidationSummary as ConsolidationSummary,
)
from boxagent.domain.memory.consolidation import (
    SessionExtractor as SessionExtractor,
)
from boxagent.domain.memory.consolidation import (
    SessionTurn as SessionTurn,
)

from .claim_store import (
    ClaimCardStore,
    Polarity,
    compact,
    is_polarity,
    json_object,
    stable_id,
    string_list,
    text_field,
    timestamp,
)
from .entity_extraction import (
    ENGLISH_NON_ENTITIES,
    normalize_speaker_name,
    speaker_names_for_node,
    strip_turn_wrappers,
)

if TYPE_CHECKING:
    from ..api.system import JevMemSystem
    from .graph_db import EventNode, Link


class _ClaimInput(TypedDict):
    subject: str
    predicate: str
    value: str
    qualifiers: tuple[str, ...]
    polarity: Polarity
    valid_from: str
    source_ids: tuple[str, ...]
    replaces: bool


class _CardInput(TypedDict):
    date: str
    topic: str
    person: str
    summary: str
    entities: tuple[str, ...]
    source_ids: tuple[str, ...]


@dataclass(frozen=True)
class _ValidatedPlan:
    entities: dict[str, list[str]]
    claims: list[_ClaimInput]
    cards: list[_CardInput]


def _array(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ValueError("Expected a JSON array")
    return list(value)


def parse_consolidation_request(
    plan_payload: object,
    turns_payload: object,
) -> tuple[ConsolidationPlan, list[SessionTurn]]:
    raw = json_object(plan_payload)
    plan = ConsolidationPlan(
        scope=compact(text_field(raw, "scope", "default")) or "default",
        session_id=text_field(raw, "session_id"),
        turn_entities={
            key: list(string_list(value))
            for key, value in json_object(raw.get("turn_entities", {})).items()
        },
        claims=[json_object(row) for row in _array(raw.get("claims", []))],
        cards=[json_object(row) for row in _array(raw.get("cards", []))],
    )
    turns = [parse_session_turn(item, default_session=plan.session_id)
             for item in _array(turns_payload)]
    if not plan.session_id or any(not (turn.source_id or turn.dia_id) for turn in turns):
        raise ValueError("Consolidation requires a session and source IDs")
    return plan, turns


def parse_session_turn(payload: object, *, default_session: str = "") -> SessionTurn:
    row = json_object(payload)
    return SessionTurn(
        source_id=text_field(row, "source_id"),
        session_id=text_field(row, "session_id", default_session),
        speaker=text_field(row, "speaker"),
        timestamp=text_field(row, "timestamp"),
        text=text_field(row, "text"),
        dia_id=text_field(row, "dia_id"),
        source_event_ids=string_list(row.get("source_event_ids")),
    )


def session_key_for_node(node: object) -> tuple[str, str] | None:
    from .graph_db import EventNode, NodeType

    if (
        isinstance(node, EventNode)
        and node.node_type == NodeType.EVENT
        and node.attributes.get("source_episode_status") != "pending"
        and node.attributes.get("source") not in {"visual_memory", "automatic_assistant", "task_result"}
        and (session_id := _session_id(node.attributes))
    ):
        return node_scope(node.attributes), session_id
    return None


def session_turn_for_node(node: object, scope: str, session_id: str) -> SessionTurn | None:
    from .graph_db import EventNode

    if isinstance(node, EventNode) and session_key_for_node(node) == (scope, session_id):
        return _session_turn(node)
    return None


def node_scope(attributes: Mapping[str, object]) -> str:
    value = attributes.get("scope")
    if not value and attributes.get("dia_id"):
        value = attributes.get("source")
    return compact(value) if isinstance(value, str) and value.strip() else "default"


def _session_id(attributes: Mapping[str, object]) -> str:
    value = attributes.get("session_id")
    return (
        str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    )


def _session_turn(node: EventNode) -> SessionTurn:
    speaker, dia_id = (
        node.attributes.get("speaker") or node.attributes.get("role"),
        node.attributes.get("dia_id"),
    )
    primary_id = node.attributes.get("source_event_id")
    source_event_ids = set(string_list(node.attributes.get("source_event_ids")))
    if isinstance(primary_id, str) and primary_id:
        source_event_ids.add(primary_id)
    return SessionTurn(
        node.node_id,
        _session_id(node.attributes),
        speaker.strip() if isinstance(speaker, str) else "",
        node.timestamp.isoformat() if node.timestamp else "",
        node.content_narrative.strip(),
        dia_id.strip() if isinstance(dia_id, str) else "",
        tuple(sorted(source_event_ids)),
    )


def _scoped_events(system: JevMemSystem, scope: str) -> dict[str, EventNode]:
    from .graph_db import EventNode, NodeType

    return {
        node.node_id: node
        for node in system.graph_db.nodes.values()
        if isinstance(node, EventNode)
        and node.node_type == NodeType.EVENT
        and node.attributes.get("source_episode_status") != "pending"
        and node_scope(node.attributes) == scope
    }


def _aliases(turns: Sequence[SessionTurn]) -> dict[str, str]:
    counts = Counter(turn.dia_id for turn in turns if turn.dia_id)
    aliases = {
        turn.dia_id: turn.source_id for turn in turns if turn.dia_id and counts[turn.dia_id] == 1
    }
    aliases.update({turn.source_id: turn.source_id for turn in turns})
    return aliases


def live_session_turns(
    system: JevMemSystem,
    scope: str,
    session_id: str,
    requested: Sequence[SessionTurn],
    *,
    strict_snapshot: bool = False,
) -> list[SessionTurn]:
    """Resolve against stored events so delayed plans cannot use forgotten sources."""
    if strict_snapshot:
        # Product snapshots use stable raw node IDs, never alternate citation aliases.
        return [
            turn for turn in requested
            if turn == session_turn_for_node(
                system.graph_db.get_node(turn.source_id), scope, session_id
            )
        ]
    nodes = _scoped_events(system, scope)
    turns = [
        _session_turn(node) for node in nodes.values() if _session_id(node.attributes) == session_id
    ]
    aliases = _aliases(turns)
    by_id = {turn.source_id: turn for turn in turns}
    selected: dict[str, SessionTurn] = {}
    for turn in requested:
        resolved = aliases.get(turn.source_id or turn.dia_id)
        if resolved is None or turn.session_id != session_id:
            continue
        actual = by_id[resolved]
        if turn.dia_id and turn.dia_id != actual.dia_id:
            continue
        original = nodes[resolved].attributes.get("original_text")
        if turn.text and turn.text.strip() not in (actual.text.strip(), original):
            continue
        selected[resolved] = actual
    return list(selected.values())


def _clean_entities(items: Iterable[str], speakers: set[str]) -> list[str]:
    cleaned: dict[str, str] = {}
    for term in items:
        name = compact(strip_turn_wrappers(term))
        key = name.casefold()
        if (
            len(name) < 2
            or len(name) > 80
            or not any(ch.isalpha() for ch in name)
            or all(word in ENGLISH_NON_ENTITIES for word in key.split())
            or normalize_speaker_name(name) in speakers
        ):
            continue
        cleaned.setdefault(key, name)
    return list(cleaned.values())


def _validate(
    plan: ConsolidationPlan, turns: Sequence[SessionTurn], *, require_all_sources: bool = False,
) -> _ValidatedPlan:
    current = [turn for turn in turns if turn.session_id == plan.session_id and turn.source_id]
    by_id = {turn.source_id: turn for turn in current}
    aliases = {key: key for key in by_id} if require_all_sources else _aliases(current)
    speakers = {
        turn.source_id: speaker_names_for_node({"speaker": turn.speaker}, turn.text)
        for turn in current
    }
    entities: dict[str, list[str]] = {}
    for key, terms in plan.turn_entities.items():
        if (node_id := aliases.get(key)) is not None:
            entities[node_id] = _clean_entities(
                [*entities.get(node_id, []), *terms], speakers[node_id]
            )

    def sources(row: dict[str, object]) -> tuple[str, ...]:
        citations = string_list(row.get("source_ids"))
        if require_all_sources and any(source not in aliases for source in citations):
            # Opaque extractor prose may still describe an invalidated source.
            return ()
        return tuple(dict.fromkeys(aliases[source] for source in citations if source in aliases))

    def latest_timestamp(evidence: tuple[str, ...]) -> str:
        latest: datetime | None = None
        value = ""
        for source_id in evidence:
            raw = by_id[source_id].timestamp.strip()
            try:
                parsed = timestamp(raw)
            except ValueError:
                continue
            if parsed is not None and (latest is None or parsed > latest):
                latest, value = parsed, raw
        return value

    claims: list[_ClaimInput] = []
    for row in plan.claims:
        try:
            subject, predicate, value = (
                text_field(row, key) for key in ("subject", "predicate", "value")
            )
            valid_from = text_field(row, "valid_from")
            timestamp(valid_from)
            polarity = text_field(row, "polarity", "positive")
        except ValueError:
            continue
        if (
            len(subject) > 40
            or any(mark in subject for mark in "。！？!?")
            or (len(subject) > 20 and "." in subject)
        ):
            continue
        evidence = sources(row)
        if subject and predicate and value and evidence and is_polarity(polarity):
            raw_replaces = row.get("replaces")
            replaces = raw_replaces is True or (
                isinstance(raw_replaces, str)
                and raw_replaces.strip().casefold() not in ("", "false", "no", "null", "none", "0")
            )
            claims.append(
                {
                    "subject": subject,
                    "predicate": predicate,
                    "value": value,
                    "qualifiers": string_list(row.get("qualifiers")),
                    "polarity": polarity,
                    "valid_from": valid_from or latest_timestamp(evidence),
                    "source_ids": evidence,
                    "replaces": replaces,
                }
            )

    cards: list[_CardInput] = []
    for row in plan.cards:
        try:
            topic, person, summary = (
                text_field(row, key) for key in ("topic", "person", "summary")
            )
            date = text_field(row, "date")
            timestamp(date)
        except ValueError:
            continue
        evidence = sources(row)
        if topic and person and summary and evidence:
            excluded = set().union(*(speakers[source] for source in evidence))
            card_entities = _clean_entities(string_list(row.get("entities")), excluded)
            if not card_entities:
                card_entities = _clean_entities(
                    (term for source in evidence for term in entities.get(source, [])),
                    excluded,
                )
            if not date:
                inferred_date = latest_timestamp(evidence)[:10]
                if len(inferred_date) == 10:
                    try:
                        timestamp(inferred_date)
                    except ValueError:
                        pass
                    else:
                        date = inferred_date
            cards.append(
                {
                    "topic": topic,
                    "person": person,
                    "summary": summary,
                    "date": date,
                    "entities": tuple(card_entities),
                    "source_ids": evidence,
                }
            )
    return _ValidatedPlan(entities, claims, cards)


def validate_consolidation_plan(
    plan: ConsolidationPlan,
    turns: Sequence[SessionTurn],
    *,
    require_all_sources: bool = False,
) -> ConsolidationPlan:
    data = _validate(plan, turns, require_all_sources=require_all_sources)
    return ConsolidationPlan(
        plan.scope,
        plan.session_id,
        data.entities,
        [
            {**row, "qualifiers": list(row["qualifiers"]), "source_ids": list(row["source_ids"])}
            for row in data.claims
        ],
        [
            {**row, "entities": list(row["entities"]), "source_ids": list(row["source_ids"])}
            for row in data.cards
        ],
    )


def remove_indexed_node(index: dict[str, set[str]], node_id: str) -> None:
    for term in list(index):
        index[term].discard(node_id)
        if not index[term]:
            del index[term]


def _active_entity(link: Link) -> bool:
    from .graph_db import LinkStatus, LinkType

    return link.link_type == LinkType.ENTITY and link.metadata.get("status") in (
        LinkStatus.ACTIVE,
        "ACTIVE",
    )


def _entity_links(
    system: JevMemSystem,
    nodes: dict[str, EventNode],
    updates: dict[str, list[str]],
    scope: str,
    cap: int,
) -> tuple[set[str], list[Link]]:
    """Compute a deterministic link diff, counting active edges at both endpoints."""
    from .graph_db import Link, LinkStatus, LinkType

    if not updates:
        return set(), []
    affected = set(updates)
    prior: dict[str, Link] = {}
    degrees: Counter[str] = Counter()
    pairs: set[tuple[str, str]] = set()
    for link in system.graph_db.links.values():
        if link.link_type != LinkType.ENTITY:
            continue
        left, right = link.source_node_id, link.target_node_id
        if (left in affected or right in affected) and link.metadata.get(
            "origin"
        ) == "session_consolidation":
            prior[link.link_id] = link
        elif _active_entity(link):
            degrees.update((left, right))
            pairs.add((min(left, right), max(left, right)))

    names = {
        key: {
            term.strip().casefold()
            for term in updates.get(key, list(string_list(node.attributes.get("entities"))))
            if term.strip() and term.strip().casefold() not in ENGLISH_NON_ENTITIES
        }
        for key, node in nodes.items()
    }
    speakers = {
        key: speaker_names_for_node(node.attributes, node.content_narrative)
        for key, node in nodes.items()
    }
    postings: dict[str, list[str]] = defaultdict(list)
    for key, terms in names.items():
        for term in terms:
            if normalize_speaker_name(term) not in speakers[key]:
                postings[term].append(key)

    shared: Counter[tuple[str, str]] = Counter()
    for term, members in postings.items():
        if len(nodes) >= 20 and len(members) / len(nodes) > 0.35:
            continue
        for left in sorted(affected.intersection(members)):
            for right in members:
                if (
                    left == right
                    or (right in affected and left > right)
                    or normalize_speaker_name(term) in (speakers[left] | speakers[right])
                ):
                    continue
                pair = (min(left, right), max(left, right))
                if pair not in pairs:
                    shared[pair] += 1

    sessions = {key: _session_id(node.attributes) for key, node in nodes.items()}

    def priority(pair: tuple[str, str]) -> tuple[bool, int, tuple[str, str]]:
        left, right = sessions[pair[0]], sessions[pair[1]]
        return not (left and right and left != right), -shared[pair], pair

    keep: set[str] = set()
    new = []
    for left, right in sorted(shared, key=priority):
        if degrees[left] >= cap or degrees[right] >= cap:
            continue
        link_id = stable_id("session_consolidation", scope, left, right)
        degrees.update((left, right))
        if link_id in prior and _active_entity(prior[link_id]):
            keep.add(link_id)
        else:
            new.append(
                Link(
                    link_id=link_id,
                    source_node_id=left,
                    target_node_id=right,
                    link_type=LinkType.ENTITY,
                    properties={"sub_type": "SHARED_ENTITY", "confidence": 0.9, "probability": 0.9},
                    metadata={
                        "controller": "jev-mem",
                        "origin": "session_consolidation",
                        "status": LinkStatus.ACTIVE,
                    },
                )
            )
    return prior.keys() - keep, new


def apply_consolidation_plan(
    system: JevMemSystem,
    claim_store: ClaimCardStore,
    plan: ConsolidationPlan,
    *,
    max_entity_links_per_node: int = 12,
    reembed: bool = False,
) -> ConsolidationSummary:
    """Apply a plan in a serialized worker, retaining legacy node identities."""
    from .memory_transaction import memory_transaction

    if type(max_entity_links_per_node) is not int or max_entity_links_per_node < 0:
        raise ValueError("max_entity_links_per_node must be a non-negative integer")
    scope = compact(plan.scope) or "default"
    nodes = _scoped_events(system, scope)
    turns = [
        _session_turn(node)
        for node in nodes.values()
        if _session_id(node.attributes) == plan.session_id
    ]
    validated = _validate(plan, turns)
    builder, graph = system.memory_builder, system.graph_db
    keywords = system.trg_memory.keyword_enricher
    metadata: dict[str, dict[str, object]] = {}
    for key, terms in validated.entities.items():
        node = nodes[key]
        ordered_keywords: dict[str, str] = {}
        for keyword in (
            *string_list(node.attributes.get("keywords")),
            *terms,
            *keywords.extract_keywords(" ".join(terms)),
            *keywords.extract_keywords(node.content_narrative),
        ):
            ordered_keywords.setdefault(keyword.casefold(), keyword)
        metadata[key] = {
            **node.attributes,
            "entities": terms,
            "keywords": list(ordered_keywords.values()),
        }
    index_terms = {
        key: {
            term.casefold()
            for term in (*validated.entities[key], *string_list(attrs.get("keywords")))
        }
        for key, attrs in metadata.items()
    }
    changed = {
        key
        for key, attrs in metadata.items()
        if attrs != nodes[key].attributes
        or any(key not in builder.node_index.get(term, ()) for term in index_terms[key])
    }
    remove, add = _entity_links(system, nodes, validated.entities, scope, max_entity_links_per_node)
    if reembed:
        import numpy as np

        encoder = system.trg_memory.encoder
        encode_document = getattr(encoder, "encode_document", encoder.encode)
        encoded = {
            key: np.asarray(
                encode_document(
                    keywords.enrich_content(nodes[key].content_narrative, metadata=attrs),
                )
            ).reshape(-1)
            for key, attrs in metadata.items()
        }
        encoded = {
            key: vector
            for key, vector in encoded.items()
            if (
                key in changed
                or vector.tolist() != nodes[key].embedding_vector
                or not system.vector_db.exists(key)
            )
        }
    else:
        encoded = {}

    recorded_at = datetime.now(UTC).isoformat()
    claims, cards = set(), set()
    with memory_transaction(
        system, claim_store, node_ids=set(metadata), vector_ids=set(encoded)
    ) as tx:
        for key in sorted(changed | encoded.keys()):
            attrs = metadata[key]
            graph.update_node(key, {"attributes": attrs})
            if key in changed:
                remove_indexed_node(builder.node_index, key)
                builder.index_event(key, nodes[key].content_narrative, attrs)
                for term in index_terms[key]:
                    builder.node_index.setdefault(term, set()).add(key)
            if key in encoded:
                vectors, vector = system.vector_db, encoded[key]
                if vectors.exists(key) and not vectors.delete_vector(key):
                    raise RuntimeError("Could not replace a stale memory vector")
                if not vectors.add_vector(
                    key,
                    vector,
                    metadata={
                        "entities": attrs["entities"],
                        "keywords": attrs["keywords"],
                    },
                ):
                    raise RuntimeError("Could not index the consolidated memory vector")
                graph.update_node(key, {"embedding_vector": vector.tolist()})
        for link_id in sorted(remove):
            graph.delete_link(link_id)
        for link in add:
            graph.add_link(link)

        for claim_input in validated.claims:
            before = claim_store.revision
            claim = claim_store.upsert_claim(scope=scope, recorded_at=recorded_at, **claim_input)
            if claim_store.revision != before:
                claims.add(claim.claim_id)
        if validated.cards:
            previous = claim_store.cards
            next_cards = claim_store.replace_session_topic_cards(
                scope=scope, session_id=plan.session_id,
                cards=validated.cards, recorded_at=recorded_at,
            )
            cards.update(card.card_id for card in next_cards if previous.get(card.card_id) != card)
        tx.changed = bool(changed or encoded or remove or add)
    system.query_engine.node_index = builder.node_index
    return ConsolidationSummary(
        turns_updated=len(changed | encoded.keys()),
        links_created=len(add),
        claims_upserted=len(claims),
        cards_upserted=len(cards),
        revision=claim_store.revision,
    )
