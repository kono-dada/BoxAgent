#!/usr/bin/env python3
"""Expose BoxAgent's vendored Jev-Mem through a JSONL worker protocol."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import time
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from itertools import zip_longest
from pathlib import Path
from typing import TYPE_CHECKING, Any

from boxagent.domain.memory.contracts import MemoryUnavailable
from boxagent.domain.memory.evidence import memory_source_aliases
from boxagent.domain.memory.policy import (
    MEMORY_TEXT_LIMIT, contains_secret, redact_memory_source, require_text,
)
from boxagent.infrastructure.memory.dialogue_support import (
    dialogue_turn,
    expand_dialogue,
    extend_dialogue,
)

from .core.claim_store import (
    ClaimCardStore,
    StructuredRecord,
    TemporalClaim,
    TopicCardRecord,
    string_list,
    structured_retrieval_text,
    timestamp,
)
from .core.entity_extraction import speaker_names_for_node
from .core.graph_db import EventNode, NodeType
from .core.memory_transaction import (
    memory_transaction,
    publish_memory_checkpoint,
    recover_memory_transaction,
)
from .core.session_consolidation import (
    apply_consolidation_plan,
    live_session_turns,
    node_scope,
    parse_consolidation_request,
    remove_indexed_node,
    session_key_for_node,
    session_turn_for_node,
    validate_consolidation_plan,
)
from .core.temporal_parser import TemporalParser
from .core.traversal_frontier import GraphNode

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

JEV_PROFILE = Path(__file__).parent / "config" / "jev_mem.json"


def node_payload(node):
    attributes = dict(getattr(node, "attributes", {}) or {})
    node_type = str(_enum_value(getattr(node, "node_type", "UNKNOWN")))
    content = (getattr(node, "content_narrative", "")
               or getattr(node, "summary", "")
               or getattr(node, "title", ""))
    timestamp = (getattr(node, "timestamp", None)
                 or getattr(node, "start_timestamp", None))
    return {
        "id": node.node_id,
        "type": node_type,
        "content": content,
        "timestamp": timestamp.isoformat() if hasattr(timestamp, "isoformat") else None,
        "metadata": attributes,
    }


def _enum_value(value):
    return getattr(value, "value", value)


def _published(node):
    return (getattr(node, "attributes", {}) or {}).get("source_episode_status") != "pending"


def inspect_node_payload(node):
    """Return only fields needed by the local dashboard."""
    attributes = getattr(node, "attributes", {}) or {}
    safe_attributes = {
        key: attributes.get(key) for key in (
            "source", "session_id", "interaction_id", "source_event_id",
            "source_event_ids", "checkpoint_id", "narrative_level", "jev_mem",
            "legacy_canonical_id", "legacy_revision", "legacy_kind",
            "legacy_source_mode",
            "modality", "evidence_id", "episode_id", "episode_role", "evidence_kind",
            "captured_at", "game", "subject", "aspect", "variant", "game_version", "chain_key",
            "dia_id", "speaker", "role", "task_id", "status",
        ) if key in attributes
    }
    entities = attributes.get("entities")
    if isinstance(entities, list):
        safe_attributes["entities"] = [
            _inspect_text(entity) for entity in entities[:100] if isinstance(entity, str)
        ]
    content = getattr(node, "content_narrative", "") or getattr(node, "summary", "")
    title = getattr(node, "title", "")
    if title and content and title not in content:
        content = f"{title} — {content}"
    elif title and not content:
        content = title
    timestamp = (getattr(node, "timestamp", None)
                 or getattr(node, "start_timestamp", None)
                 or getattr(node, "date_time", None))
    source = attributes.get("source") if isinstance(attributes, dict) else None
    return {
        "id": str(node.node_id),
        "type": str(_enum_value(getattr(node, "node_type", "UNKNOWN"))),
        "content": str(content or "")[:8000],
        "timestamp": timestamp.isoformat() if hasattr(timestamp, "isoformat") else (str(timestamp) if timestamp else None),
        "source": str(source)[:200] if isinstance(source, (str, int, float, bool)) else None,
        "metadata": safe_attributes,
    }


def _activation_node_payload(node):
    """Build sanitized node data including original text for activation inspection."""
    attributes = getattr(node, "attributes", {}) or {}
    payload = inspect_node_payload(node)
    raw_text = attributes.get("original_text") if isinstance(attributes, dict) else None
    if isinstance(raw_text, str) and raw_text.strip():
        payload["content"] = raw_text[:8000]
    elif not payload.get("content"):
        title = getattr(node, "title", "")
        payload["content"] = str(title or "")[:8000]
    dia_id = attributes.get("dia_id") if isinstance(attributes, dict) else None
    speaker = (
        (attributes.get("speaker") or attributes.get("role"))
        if isinstance(attributes, dict)
        else None
    )
    payload["dia_id"] = str(dia_id)[:80] if isinstance(dia_id, (str, int, float, bool)) else None
    payload["speaker"] = str(speaker)[:120] if isinstance(speaker, (str, int, float, bool)) else None
    return payload


def inspect_link_payload(link):
    properties = getattr(link, "properties", {}) or {}
    subtype = properties.get("sub_type") if isinstance(properties, dict) else None
    return {
        "id": str(link.link_id),
        "source": str(link.source_node_id),
        "target": str(link.target_node_id),
        "type": str(_enum_value(getattr(link, "link_type", "UNKNOWN"))),
        "subtype": str(_enum_value(subtype)) if subtype is not None else None,
    }


def _source_event_ids(metadata):
    """Normalize provenance so automatic and explicit writes share one identity."""
    if not isinstance(metadata, dict):
        return set()
    values = []
    if metadata.get("source_event_id"):
        values.append(metadata["source_event_id"])
    values.extend(metadata.get("source_event_ids") or ())
    return {str(value).strip() for value in values if str(value).strip()}


@dataclass(frozen=True)
class _StructuredRecords:
    claims: list[tuple[TemporalClaim, list[EventNode]]]
    cards: list[tuple[TopicCardRecord, list[EventNode]]]
    claim_ids: list[str]
    card_ids: list[str]
    drilldown_node_ids: list[str]


def _resolve_scope(
    scope: object, *, published: Sequence[GraphNode], graph: Mapping[str, GraphNode],
) -> str:
    if isinstance(scope, str):
        return scope.strip()
    scopes = {node_scope(node.attributes) for node in published}
    if not scopes:
        scopes = {node_scope(node.attributes) for node in graph.values() if _published(node)}
    return next(iter(scopes)) if len(scopes) == 1 else "default"


def _dia_id(node: GraphNode) -> str:
    value = node.attributes.get("dia_id")
    return value if isinstance(value, str) else ""


def _published_events(
    graph: Mapping[str, GraphNode], *, scope: str | None = None,
) -> tuple[dict[str, EventNode], dict[str, str | None]]:
    nodes: dict[str, EventNode] = {}
    aliases: dict[str, str | None] = {}
    for node in graph.values():
        if not isinstance(node, EventNode) or not _published(node):
            continue
        if scope is not None and node_scope(node.attributes) != scope:
            continue
        nodes[node.node_id] = node
        for alias in memory_source_aliases(node.attributes):
            aliases[alias] = None if alias in aliases else node.node_id
    return nodes, aliases


def _inspect_text(value: str, limit: int = 200) -> str:
    return redact_memory_source(" ".join(value.split()))[:limit]


def _inspect_time(value: str) -> datetime:
    try:
        parsed = timestamp(value)
    except ValueError:
        parsed = None
    return parsed or datetime.min.replace(tzinfo=timezone.utc)


class _StructuredSources:
    def __init__(self, graph: Mapping[str, GraphNode]) -> None:
        self.scopes: dict[str, str] = {}
        self.aliases: dict[tuple[str, str], set[str]] = {}
        for node in graph.values():
            if not _published(node):
                continue
            scope = node_scope(node.attributes)
            self.scopes[node.node_id] = scope
            for alias in memory_source_aliases(node.attributes):
                self.aliases.setdefault((scope, alias), set()).add(node.node_id)

    def node_ids(self, scope: str, source: str) -> set[str]:
        if self.scopes.get(source) == scope:
            return {source}
        return self.aliases.get((scope, source), set())

    def has_source(self, scope: str, source: str) -> bool:
        return bool(self.node_ids(scope, source))


def _inspect_structured_records(
    store: ClaimCardStore | None, graph: Mapping[str, GraphNode],
) -> tuple[list[dict[str, object]], list[dict[str, object]], dict[str, int]]:
    counts = {"claim_count": 0, "active_claim_count": 0, "card_count": 0}
    if store is None or not store.has_entries():
        return [], [], counts

    live = _StructuredSources(graph)

    def resolve(record: StructuredRecord) -> list[str]:
        ids = []
        for source in record.source_ids:
            candidates = live.node_ids(record.scope, source)
            if len(candidates) == 1:
                node_id = next(iter(candidates))
                if 0 < len(node_id) <= 200 and not contains_secret(node_id):
                    ids.append(node_id)
        return list(dict.fromkeys(ids))

    claims = [(row, ids) for row in store.claims.values() if (ids := resolve(row))]
    cards = [(row, ids) for row in store.cards.values() if (ids := resolve(row))]
    counts.update(
        claim_count=len(claims),
        active_claim_count=sum(row.status == "active" for row, _ in claims),
        card_count=len(cards),
    )
    claims.sort(key=lambda entry: entry[0].claim_id)
    claims.sort(key=lambda entry: (
        entry[0].status == "active", _inspect_time(entry[0].valid_from or entry[0].recorded_at),
    ), reverse=True)
    cards.sort(key=lambda entry: entry[0].card_id)
    cards.sort(key=lambda entry: _inspect_time(entry[0].date or entry[0].recorded_at), reverse=True)

    return [
        {
            "claim_id": _inspect_text(row.claim_id), "scope": _inspect_text(row.scope),
            "subject": _inspect_text(row.subject), "predicate": _inspect_text(row.predicate),
            "value": _inspect_text(row.value, 8000),
            "qualifiers": [_inspect_text(value) for value in row.qualifiers[:100]],
            "polarity": row.polarity, "status": row.status,
            "valid_from": _inspect_text(row.valid_from), "valid_until": _inspect_text(row.valid_until),
            "recorded_at": _inspect_text(row.recorded_at),
            "supersedes": _inspect_text(row.supersedes) if row.supersedes else None,
            "superseded_by": _inspect_text(row.superseded_by) if row.superseded_by else None,
            "source_ids": [_inspect_text(value) for value in row.source_ids[:200]],
            "resolved_source_ids": ids[:200],
        }
        for row, ids in claims[:200]
    ], [
        {
            "card_id": _inspect_text(row.card_id), "scope": _inspect_text(row.scope),
            "session_id": _inspect_text(row.session_id), "date": _inspect_text(row.date),
            "topic": _inspect_text(row.topic), "person": _inspect_text(row.person),
            "summary": _inspect_text(row.summary, 8000),
            "entities": [_inspect_text(value) for value in row.entities[:100]],
            "source_ids": [_inspect_text(value) for value in row.source_ids[:200]],
            "resolved_source_ids": ids[:200],
        }
        for row, ids in cards[:200]
    ], counts


def _evidence_id(node: GraphNode) -> str:
    # Product events use their source event ID where no benchmark dialogue ID exists.
    value = _dia_id(node) or node.attributes.get("source_event_id")
    return value if isinstance(value, str) else ""



@dataclass(frozen=True)
class _SourcePair:
    record: StructuredRecord
    node: EventNode
    person: str
    record_terms: set[str]
    source_terms: set[str]
    dated: bool


@dataclass(frozen=True)
class _SourceVectors:
    """Normalized joint vectors and the original, undiluted record vectors."""

    joint: NDArray[np.float32]
    summaries: NDArray[np.float32]
    record_indices: NDArray[np.intp]


def _unit_rows(values: object) -> NDArray[np.float32]:
    import numpy as np

    array = np.atleast_2d(np.asarray(values, dtype=np.float32))
    if not np.isfinite(array).all():
        raise ValueError("Non-finite embedding")
    norms = np.linalg.norm(array, axis=1, keepdims=True)
    return np.divide(array, norms, out=np.zeros_like(array), where=norms > 0)


def _person_pattern(name: str) -> re.Pattern[str]:
    escaped = re.escape(name)
    return re.compile(rf"(?<!\w){escaped}(?!\w)" if name.isascii() else escaped)


class _SourceIndex:
    """In-memory lexical and dense features for one scope and store revision."""

    _GROUNDED_SUMMARY_COSINE = 0.37
    _PARAPHRASE_SUMMARY_COSINE = 0.48
    _SUMMARY_SOURCE_LIMIT = 2

    def __init__(
        self, store: ClaimCardStore, scope: str, nodes: Mapping[str, EventNode],
        aliases: Mapping[str, str | None], graph_keys: Mapping[str, GraphNode],
        encoder: object, vector_db: object,
    ) -> None:
        self.store = store
        self.encoder = encoder if getattr(encoder, "use_openai", None) is False else None
        self.pairs: list[_SourcePair] = []
        self.people: dict[str, re.Pattern[str]] = {}
        source_texts: dict[str, str] = {}
        source_terms: dict[str, set[str]] = {}
        record_texts: dict[StructuredRecord, str] = {}
        for record in store.readable_records(scope, include_historical=True):
            person, synopsis, extra_terms = structured_retrieval_text(record)
            person = next(iter(speaker_names_for_node({"speaker": person})), "")
            record_terms = store.lexical_terms(f"{synopsis} {extra_terms}")
            dated = bool(record.valid_from if isinstance(record, TemporalClaim) else record.date)
            resolved_ids = dict.fromkeys(
                source if source in graph_keys else aliases.get(source)
                for source in record.source_ids
            )
            for key in resolved_ids:
                if key is None or (node := nodes.get(key)) is None:
                    continue
                if key not in source_texts:
                    content = node.attributes.get("original_text") or node.content_narrative
                    keywords = " ".join(string_list(node.attributes.get("keywords")))
                    source_texts[key] = f"{content} {keywords}"
                    source_terms[key] = store.lexical_terms(source_texts[key])
                    for name in speaker_names_for_node(node.attributes, node.content_narrative):
                        self.people.setdefault(name, _person_pattern(name))
                self.pairs.append(_SourcePair(
                    record, node, person, record_terms, source_terms[key], dated,
                ))
                if person:
                    self.people.setdefault(person, _person_pattern(person))
                record_texts[record] = synopsis
        self.vectors = self._pair_vectors(record_texts, source_texts, nodes, vector_db)

    def _pair_vectors(
        self, records: dict[StructuredRecord, str], texts: dict[str, str],
        nodes: Mapping[str, EventNode], vector_db: object,
    ) -> _SourceVectors | None:
        encode = getattr(self.encoder, "encode_document", None)
        if not callable(encode):
            encode = getattr(self.encoder, "encode_batch", None)
        if not callable(encode):
            encode = getattr(self.encoder, "encode", None)
        if not records or not callable(encode):
            return None
        try:
            import numpy as np

            get_vector = getattr(vector_db, "get_vector", None)
            source_vectors: dict[str, object] = {}
            missing: list[str] = []
            for key in texts:
                vector = nodes[key].embedding_vector
                if vector is None and callable(get_vector):
                    vector = getattr(get_vector(key), "vector", None)
                if vector is None:
                    missing.append(key)
                else:
                    source_vectors[key] = vector
            batch = _unit_rows(encode([*records.values(), *(texts[key] for key in missing)]))
            if len(batch) != len(records) + len(missing):
                return None
            record_indices = {record: i for i, record in enumerate(records)}
            indices = np.asarray([record_indices[p.record] for p in self.pairs], dtype=np.intp)
            # The joint matrix owns the source features. Keep only the small
            # record matrix when the encoder also had to encode missing turns.
            summaries = batch[:len(records)].copy() if missing else batch
            source_vectors.update(zip(missing, batch[len(records):], strict=True))
            source_rows = _unit_rows([source_vectors[pair.node.node_id] for pair in self.pairs])
            joint = _unit_rows(0.75 * source_rows + 0.25 * summaries[indices])
            return _SourceVectors(joint, summaries, indices)
        except (AttributeError, ImportError, OSError, RuntimeError, TypeError, ValueError):
            return None

    def _semantic_scores(
        self, question: str, row_indices: list[int],
    ) -> list[tuple[float, float]] | None:
        """Score both channels with a single local query embedding."""
        encode = getattr(self.encoder, "encode_query", None)
        if not callable(encode):
            encode = getattr(self.encoder, "encode", None)
        if not row_indices or self.vectors is None or not callable(encode):
            return None
        try:
            query = _unit_rows(encode(question))
            if query.shape == (1, self.vectors.joint.shape[1]):
                joint = self.vectors.joint @ query[0]
                summaries = self.vectors.summaries @ query[0]
                return [(float(joint[i]), float(summaries[self.vectors.record_indices[i]]))
                        for i in row_indices]
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
            pass
        return None

    def rank(
        self, question: str, *, temporal: bool, seen: set[str],
    ) -> list[tuple[float, _SourcePair]]:
        """Keep joint matches, then let strong summaries nominate up to two new sources."""
        cleaned = question.casefold()
        named = {name for name, pattern in self.people.items() if pattern.search(cleaned)}
        for name in sorted(named, key=len, reverse=True):
            cleaned = self.people[name].sub(" ", cleaned)
        terms = self.store.lexical_terms(cleaned)
        denominator = max(1, min(3, len(terms)))

        candidates = []
        for i, pair in enumerate(self.pairs):
            record = pair.record
            if isinstance(record, TemporalClaim) and record.status != "active" and not temporal:
                continue
            if named and pair.person and pair.person not in named:
                continue
            record_hits = len(terms & pair.record_terms)
            source_hits = len(terms & pair.source_terms)
            lexical = min(1.0, (0.65 * source_hits + 0.35 * record_hits) / denominator)
            candidates.append((i, lexical, record_hits, pair.person in named))

        similarities = self._semantic_scores(question, [item[0] for item in candidates])

        ranked: list[tuple[float, _SourcePair]] = []
        nominees: list[tuple[float, float, _SourcePair]] = []
        for j, (i, lexical, record_hits, person_match) in enumerate(candidates):
            pair = self.pairs[i]
            temporal_boost = 0.025 if temporal and pair.dated else 0.0
            if similarities is None:
                if lexical < 0.16:
                    continue
                score = lexical
            else:
                semantic, summary = similarities[j]
                # A purely semantic nomination needs stronger evidence than a
                # synopsis that also matches the question lexically.
                threshold = (
                    self._GROUNDED_SUMMARY_COSINE if record_hits else self._PARAPHRASE_SUMMARY_COSINE
                )
                if summary >= threshold:
                    nominees.append((summary, semantic, pair))
                if not (lexical or person_match):
                    continue
                score = 0.65 * semantic + 0.35 * lexical
                if not (lexical or semantic >= 0.37) or score < 0.24:
                    continue
            ranked.append((score + temporal_boost, pair))
        ranked.sort(key=lambda item: (-item[0], item[1].node.node_id))
        covered = seen | {pair.node.node_id for _, pair in ranked}
        nominated: set[StructuredRecord] = set()
        for summary, _, pair in sorted(
            nominees, key=lambda item: (-item[0], -item[1], item[2].node.node_id),
        ):
            if pair.record in nominated or pair.node.node_id in covered:
                continue
            ranked.append((summary, pair))
            covered.add(pair.node.node_id)
            nominated.add(pair.record)
            if len(nominated) == self._SUMMARY_SOURCE_LIMIT:
                break
        return ranked

class Worker:
    claim_store: ClaimCardStore | None = None
    durable_remember: bool = False
    _session_sources: dict[tuple[str, str], set[str]] | None = None
    _drilldown_index: _SourceIndex | None = None
    _drilldown_signature: tuple[object, ...] = ()

    def __init__(self, cache_dir: Path, backend: str, *, durable_remember: bool = False) -> None:
        if backend not in {"auto", "jev", "mock"}:
            raise ValueError("backend must be auto, jev or mock")
        use_jev = backend != "mock"
        if use_jev and not os.getenv("TYPESAFE_API_KEY"):
            raise MemoryUnavailable("长期记忆需要决策模型密钥；不会自动切换到 mock")
        recover_memory_transaction(cache_dir)
        self.claim_store = ClaimCardStore(cache_dir / "claims_cards.json")
        # Third-party initialization can print progress; stdout belongs solely
        # to the JSONL protocol, so redirect incidental output to stderr.
        with contextlib.redirect_stdout(sys.stderr):
            from boxagent.infrastructure.memory.jev_mem.api import JevMemConfig, JevMemSystem
            from boxagent.infrastructure.memory.jev_mem.core.query_engine import QueryEngine
            config = JevMemConfig.load(
                JEV_PROFILE,
                jev_mock=not use_jev, fallback_to_magma=False,
                audit_path=str(cache_dir / "decisions.jsonl"),
            )
            self.system = JevMemSystem(cache_dir=str(cache_dir), jev_config=config)
            if (cache_dir / "graph.json").is_file():
                self.system.load_memory()
            direct_config = replace(
                config, traversal_policy="legacy", anchor_count=min(config.anchor_count, 5),
                answer_top_k=min(config.answer_top_k, 8),
                multihop_top_k=min(config.multihop_top_k, 12),
                maximum_depth=min(config.maximum_depth, 2),
                maximum_nodes=min(config.maximum_nodes, 12),
                maximum_edges=min(config.maximum_edges, 40),
                maximum_jev_calls=min(config.maximum_jev_calls, 3),
                # Routing and stopping are separate network decisions. Keep
                # their combined deadline inside the frontend reference budget.
                max_latency_seconds=min(config.max_latency_seconds, 1.25),
            )
            self.direct_query_engine = QueryEngine(
                self.system.trg_memory, self.system.memory_builder.node_index,
                jev_config=direct_config, jev_client=self.system.memory_builder.jev)
        self.cache_dir = cache_dir
        self.backend = "jev" if use_jev else "mock"
        self.durable_remember = durable_remember
        if self.durable_remember:
            self._index_session_sources()

    def _index_session_sources(self) -> None:
        self._session_sources = {}
        for node in self.system.graph_db.nodes.values():
            if key := session_key_for_node(node):
                self._session_sources.setdefault(key, set()).add(node.node_id)

    def _select_structured_records(
        self, question: str, *, store: ClaimCardStore, scope: str, anchor_ids: set[str],
        require_topical_match: bool, max_claims: int, max_cards: int,
        max_drilldown_nodes: int = 8, hybrid: bool = False,
    ) -> _StructuredRecords:
        graph = self.system.graph_db.nodes
        nodes, aliases = _published_events(graph, scope=scope)

        if hybrid:
            signature = (
                store, store.revision, scope,
                tuple(
                    (key, id(node), id(node.attributes), id(node.embedding_vector))
                    for key, node in nodes.items()
                ),
            )
            if self._drilldown_index is None or self._drilldown_signature != signature:
                encoder = getattr(getattr(self.system, "trg_memory", None), "encoder", None)
                self._drilldown_index = _SourceIndex(
                    store, scope, nodes, aliases, graph, encoder,
                    getattr(self.system, "vector_db", None),
                )
                self._drilldown_signature = signature
            return self._ranked_structured_records(
                self._drilldown_index, question, anchor_ids, max_claims, max_cards,
                max_drilldown_nodes,
            )

        def resolve(source: str) -> EventNode | None:
            if source in graph:
                return nodes.get(source)
            node_id = aliases.get(source)
            return nodes.get(node_id) if node_id is not None else None

        def eligible(record: TemporalClaim | TopicCardRecord) -> bool:
            return any(resolve(source) is not None for source in record.source_ids)

        def citations(source_ids: tuple[str, ...]) -> list[EventNode]:
            resolved = {
                node.node_id: node
                for source in source_ids if (node := resolve(source)) is not None
            }
            return list(resolved.values())[:4]

        claims = [
            (record, citations(record.source_ids))
            for record in store.query_claims(
                question, scope=scope,
                include_historical=TemporalParser().is_temporal_question(question),
                eligible=eligible, limit=max_claims, require_topical_match=require_topical_match,
            )
        ]
        cards = [
            (record, citations(record.source_ids))
            for record in store.query_topic_cards(
                question, scope=scope, eligible=eligible, limit=max_cards,
                require_topical_match=require_topical_match,
            )
        ]
        claim_ids = list(dict.fromkeys(
            source_id for _, sources in claims for node in sources
            if (source_id := _evidence_id(node))
        ))
        card_ids = list(dict.fromkeys(
            source_id for _, sources in cards for node in sources
            if (source_id := _evidence_id(node))
        ))
        drilldown_node_ids: list[str] = []
        if max_drilldown_nodes:
            seen = set(anchor_ids)
            for pair in zip_longest(
                (sources for _, sources in claims), (sources for _, sources in cards),
                fillvalue=[],
            ):
                for sources in pair:
                    remaining = min(2, max_drilldown_nodes - len(drilldown_node_ids))
                    selected = [node.node_id for node in sources if node.node_id not in seen]
                    drilldown_node_ids.extend(selected[:remaining])
                    seen.update(selected[:remaining])
                if len(drilldown_node_ids) >= max_drilldown_nodes:
                    break
        return _StructuredRecords(claims, cards, claim_ids, card_ids, drilldown_node_ids)

    @staticmethod
    def _ranked_structured_records(
        index: _SourceIndex, question: str, seen: set[str],
        max_claims: int, max_cards: int, cap: int,
    ) -> _StructuredRecords:
        claims: dict[TemporalClaim, list[EventNode]] = {}
        cards: dict[TopicCardRecord, list[EventNode]] = {}
        drilldown: dict[str, None] = {}
        temporal = TemporalParser().is_temporal_question(question)
        for _, pair in index.rank(question, temporal=temporal, seen=seen):
            record, node = pair.record, pair.node
            if node.node_id not in seen and len(drilldown) < cap:
                drilldown.setdefault(node.node_id, None)
            if isinstance(record, TemporalClaim):
                if record in claims or len(claims) < max_claims:
                    claims.setdefault(record, []).append(node)
            elif record in cards or len(cards) < max_cards:
                cards.setdefault(record, []).append(node)

        claim_rows = [(record, nodes[:4]) for record, nodes in claims.items()]
        card_rows = [(record, nodes[:4]) for record, nodes in cards.items()]
        return _StructuredRecords(
            claim_rows, card_rows,
            list(dict.fromkeys(dia for _, nodes in claim_rows for node in nodes
                               if (dia := _evidence_id(node)))),
            list(dict.fromkeys(dia for _, nodes in card_rows for node in nodes
                               if (dia := _evidence_id(node)))),
            list(drilldown),
        )

    @staticmethod
    def _structured_evidence(
        evidence: str, records: _StructuredRecords, *, prefix: bool,
    ) -> str:
        claim_lines, card_lines = [], []
        for claim, sources in records.claims:
            names = ", ".join(_dia_id(node) or node.node_id for node in sources)
            bounds = " / ".join(part for part in (claim.valid_from, claim.valid_until) if part)
            status = f"{claim.status}, {bounds}" if bounds else claim.status
            claim_lines.append(
                f"- {claim.subject[:80]} | {claim.predicate[:60]} | {claim.value[:180]} "
                f"({claim.polarity}, {status}) [sources: {names}]"
            )
        for card, sources in records.cards:
            names = ", ".join(_dia_id(node) or node.node_id for node in sources)
            card_lines.append(
                f"- [{card.date or 'undated'} | {card.person[:80]} | {card.topic[:80]}] "
                f"{card.summary[:240]} [sources: {names}]"
            )
        blocks = []
        if claim_lines:
            blocks.append("Active Structured Claims:\n" + "\n".join(claim_lines))
        if card_lines:
            blocks.append("Cross-Session Topic Summary:\n" + "\n".join(card_lines))
        ordered = [*blocks, evidence] if prefix else [evidence, *blocks]
        return "\n\n".join(block for block in ordered if block)

    def _forget(self, memory_ids: list[str]) -> dict[str, object]:
        graph, vectors, builder = self.system.graph_db, self.system.vector_db, self.system.memory_builder
        nodes = {key: graph.get_node(key) for key in memory_ids}
        missing = [key for key, node in nodes.items() if node is None]
        affected = {key for key, node in nodes.items() if node is not None}
        if not affected:
            return {"deleted": [], "missing": missing, "memory_count": len(graph.nodes),
                    "claims_removed": 0, "cards_removed": 0}

        # Compute the cascade before starting the transaction so all affected
        # vectors, indexes and links can be restored on a failed commit.
        entities = {key: node for key, node in graph.nodes.items()
                    if node.node_type == NodeType.ENTITY and key not in affected}
        if entities:
            lost_links = {link for key in affected for link in graph.node_to_links.get(key, ())}
            orphans = {key: node for key, node in entities.items()
                       if lost_links.issuperset(graph.node_to_links.get(key, ()))}
            nodes.update(orphans)
            affected.update(orphans)

        store = self.claim_store
        transaction = (
            memory_transaction(self.system, store, node_ids=affected, vector_ids=affected)
            if store is not None else contextlib.nullcontext()
        )
        deleted = []
        claims_removed, cards_removed = 0, 0
        with contextlib.redirect_stdout(sys.stderr), transaction as change:
            for key, node in nodes.items():
                if node is None:
                    continue
                payload = node_payload(node)
                if not graph.delete_node(key):
                    raise RuntimeError("failed to delete graph node: " + key)
                if vectors.exists(key) and not vectors.delete_vector(key):
                    raise RuntimeError("failed to delete vector: " + key)
                remove_indexed_node(builder.node_index, key)
                deleted.append(payload)
            if store is not None and store.has_entries():
                live = _StructuredSources(graph.nodes)
                for key, node in nodes.items():
                    if node is None:
                        continue
                    scope = node_scope(node.attributes)
                    results = [store.forget_source(key)]
                    results.extend(
                        store.forget_source(alias, scope=scope)
                        for alias in memory_source_aliases(node.attributes)
                        if alias != key and not live.has_source(scope, alias)
                    )
                    claims_removed += sum(len(result["removed_claims"]) for result in results)
                    cards_removed += sum(len(result["removed_cards"]) for result in results)
                pruned = store.prune_unbacked(live.has_source)
                claims_removed += len(pruned["removed_claims"])
                cards_removed += len(pruned["removed_cards"])
            self.system.query_engine.node_index = builder.node_index
            if change is None:
                self.system.save_memory()
            else:
                change.changed = True
        if deleted:
            if self._session_sources is not None:
                for node in nodes.values():
                    if node is not None and (key := session_key_for_node(node)):
                        source_ids = self._session_sources.get(key)
                        if source_ids is not None:
                            source_ids.discard(node.node_id)
                            if not source_ids:
                                del self._session_sources[key]
            self._drilldown_index = None
            self._drilldown_signature = ()
            builder.jev.audit.emit(
                "memory_forgotten", deleted_count=len(deleted), missing_count=len(missing),
            )
        return {
            "deleted": deleted, "missing": missing, "memory_count": len(graph.nodes),
            "claims_removed": claims_removed, "cards_removed": cards_removed,
        }

    def save_remember_checkpoint(self) -> None:
        if self.durable_remember and self.claim_store is not None:
            publish_memory_checkpoint(self.system, self.claim_store)
        else:
            self.system.save_memory()

    def _rewrite_remembered_turn(
        self, node: EventNode, text: str,
        attributes: dict[str, object], metadata: Mapping[str, object],
    ) -> None:
        builder = self.system.memory_builder
        trg = self.system.trg_memory
        attributes.setdefault("raw_asr_text", attributes.get("original_text") or node.content_narrative)
        entities = (
            metadata["entities"] if "entities" in metadata else
            builder._simple_entity_extraction(text, speaker=str(metadata.get("speaker") or ""))
        )
        if not isinstance(entities, list) or any(not isinstance(item, str) for item in entities):
            raise ValueError("entities must be a list of strings")
        keywords = trg.keyword_enricher.extract_keywords(text)
        attributes.update(
            raw_content=text, original_text=text, entities=sorted(set(entities)),
            keywords=keywords,
        )
        updates: dict[str, object] = {"content_narrative": text, "attributes": attributes}
        if (encoder := getattr(trg, "encoder", None)) is not None:
            import numpy as np

            enriched = trg.keyword_enricher.enrich_content(text, metadata=attributes)
            vector = np.asarray(getattr(encoder, "encode_document", encoder.encode)(enriched)).reshape(-1)
            vectors = self.system.vector_db
            prior = vectors.get_vector(node.node_id)
            vector_metadata = {
                **(prior.metadata if prior is not None else {}),
                "timestamp": node.timestamp.isoformat() if node.timestamp else None,
                "keywords": attributes["keywords"], "entities": attributes["entities"],
            }
            if not vector.size or not np.isfinite(vector).all():
                raise ValueError("Invalid corrected memory vector")
            if vectors.exists(node.node_id) and not vectors.delete_vector(node.node_id):
                raise RuntimeError("Could not replace the prior memory vector")
            if not vectors.add_vector(node.node_id, vector, metadata=vector_metadata):
                raise RuntimeError("Could not index the corrected memory vector")
            updates["embedding_vector"] = vector.tolist()
        self.system.graph_db.update_node(node.node_id, updates)
        remove_indexed_node(builder.node_index, node.node_id)
        builder.index_event(node.node_id, text, attributes)
        for term in (*entities, *keywords):
            builder.node_index.setdefault(term.casefold(), set()).add(node.node_id)

    def _reuse_remembered_turns(
        self, reused: Sequence[tuple[GraphNode, Mapping[str, object], str]],
    ) -> bool:
        rewritten = {
            node.node_id for node, metadata, text in reused
            if isinstance(node, EventNode) and metadata.get("explicit")
            and text and text != node.content_narrative
        }
        store = self.claim_store
        transaction = (
            memory_transaction(self.system, store, node_ids={node.node_id for node, _, _ in reused},
                               vector_ids=rewritten)
            if rewritten and store is not None else contextlib.nullcontext()
        )
        with transaction as change:
            for existing, metadata, text in reused:
                attributes = dict(existing.attributes or {})
                combined = _source_event_ids(attributes) | _source_event_ids(metadata)
                attributes["source_event_ids"] = sorted(combined)
                if metadata.get("explicit"):
                    attributes["explicit"] = True
                    attributes["source"] = metadata.get("source", "explicit")
                    if isinstance(existing, EventNode) and text and text != existing.content_narrative:
                        self._rewrite_remembered_turn(existing, text, attributes, metadata)
                        continue
                existing.attributes = attributes
            if change is not None:
                change.changed = True
        if rewritten:
            self.system.query_engine.node_index = self.system.memory_builder.node_index
            self._drilldown_index = None
            self._drilldown_signature = ()
        return bool(rewritten and store is not None)

    def _observe_assistant_message(self, observation: object, user_text: object) -> dict[str, object]:
        if not isinstance(observation, dict) or not isinstance(user_text, str):
            raise ValueError("Expected assistant observation and user text")
        content = observation.get("content")
        if isinstance(content, str) and not content.strip():
            return {"admitted": 0, "rejected": 0}
        content = require_text(content, name="content", limit=MEMORY_TEXT_LIMIT)
        if contains_secret(content):
            return {"admitted": 0, "rejected": 1, "reason": "secret"}
        raw = observation.get("metadata")
        if not isinstance(raw, dict):
            raise ValueError("Expected assistant observation metadata")
        metadata = {key: require_text(raw.get(key), name=key, limit=200)
                    for key in ("source_event_id", "session_id", "interaction_id")}
        occurred_at = timestamp(require_text(observation.get("timestamp"),
                                             name="timestamp", limit=100))
        if occurred_at is None:
            raise ValueError("Assistant observation timestamp is required")
        event_id = metadata["source_event_id"]
        existing = next((node for node in self.system.graph_db.nodes.values()
                         if node.attributes.get("source") == "automatic_assistant"
                         and node.attributes.get("source_event_id") == event_id), None)
        builder = self.system.memory_builder
        if existing is not None:
            assessment = existing.attributes.get("jev_mem", {})
            decision = {"status": "admitted", "memory_id": existing.node_id, "source_event_id": event_id,
                        "score": assessment.get("admission_score"), "reason": "assistant_admitted",
                        "signals": assessment.get("admission", {})}
            node = existing
        else:
            node = builder.observe_assistant_message(
                content, redact_memory_source(user_text)[:MEMORY_TEXT_LIMIT], occurred_at, metadata,
            )
            decision = builder.last_decision
        if node is not None:
            self.save_remember_checkpoint()
        return {"admitted": int(node is not None), "rejected": int(node is None),
                "decisions": [decision], "created": [node_payload(node)] if node is not None and existing is None else [],
                "reused": [node_payload(existing)] if existing is not None else []}

    def _record_task_result(self, raw: object) -> dict[str, object]:
        if not isinstance(raw, dict):
            raise ValueError("Expected task result")
        summary = require_text(raw.get("summary"), name="summary", limit=MEMORY_TEXT_LIMIT)
        if contains_secret(summary):
            return {"admitted": 0, "rejected": 1, "reason": "secret"}
        task_id = require_text(raw.get("task_id"), name="task_id", limit=160)
        session_id = require_text(raw.get("session_id"), name="session_id", limit=200)
        interaction_id = require_text(raw.get("interaction_id"), name="interaction_id", limit=200)
        occurred_at = raw.get("occurred_at")
        if not isinstance(occurred_at, (int, float)) or isinstance(occurred_at, bool):
            raise ValueError("Task result timestamp is required")
        source_event_id = f"task:{task_id}"
        existing = self.system.graph_db.get_node(source_event_id) is not None
        node = self.system.memory_builder.record_task_result(
            task_id=task_id, session_id=session_id, interaction_id=interaction_id, summary=summary,
            timestamp=datetime.fromtimestamp(occurred_at, timezone.utc), source_event_id=source_event_id,
        )
        self.save_remember_checkpoint()
        return {"admitted": 1, "rejected": 0, "reason": "task_result",
                "decisions": [{"status": "admitted", "reason": "task_result", "score": 1.0,
                               "source_event_id": source_event_id, "memory_id": node.node_id, "signals": {}}],
                "created": [] if existing else [node_payload(node)],
                "reused": [node_payload(node)] if existing else []}

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        store = self.claim_store
        if store is not None:
            recover_memory_transaction(store.path.parent)
        operation = request.get("operation")
        if operation == "health":
            return {"status": "ready", "backend": self.backend,
                    "cache_dir": str(self.cache_dir),
                    "memory_count": len(self.system.graph_db.nodes)}
        if operation == "remember":
            observations = request.get("observations")
            if not isinstance(observations, list) or not observations:
                raise ValueError("observations must be a non-empty list")
            reused: list[tuple[GraphNode, Mapping[str, object], str]] = []
            pending = []
            nodes = tuple(self.system.graph_db.nodes.values())
            for observation in observations:
                metadata = observation.get("metadata") or {}
                provenance = _source_event_ids(metadata)
                existing = next((node for node in nodes
                                 if getattr(node, "attributes", {}).get("source") != "visual_memory"
                                 and provenance & _source_event_ids(
                                     getattr(node, "attributes", {}) or {})), None)
                if existing is None:
                    pending.append(observation)
                    continue
                # A Final User Message may first enter the automatic admission
                # queue and later trigger the explicit remember tool. They are
                # the same evidence, not two memories. Preserve one Jev node
                # and strengthen its provenance when the explicit path wins.
                reused.append((existing, metadata, str(observation.get("content") or "").strip()))
            before = set(self.system.graph_db.nodes)
            with contextlib.redirect_stdout(sys.stderr):
                saved = self._reuse_remembered_turns(reused)
                result = (self.system.build_memory_from_conversation(pending)
                          if pending else {"admitted": 0, "rejected": 0})
                if pending or not saved:
                    self.save_remember_checkpoint()
            created_ids = [node_id for node_id in self.system.graph_db.nodes
                           if node_id not in before]
            if self._session_sources is not None:
                # A delivery retry can reuse a node whose prior save failed.
                for node_id in [*created_ids, *(node.node_id for node, _, _ in reused)]:
                    if key := session_key_for_node(self.system.graph_db.get_node(node_id)):
                        self._session_sources.setdefault(key, set()).add(node_id)
            batch_decisions = result.get("decisions")
            decisions = list(batch_decisions) if isinstance(batch_decisions, list) else []
            decisions.extend({
                "status": "admitted", "memory_id": node.node_id,
                "source_event_id": str(metadata.get("source_event_id") or
                                       min(_source_event_ids(dict(metadata)), default="")),
                "score": 1.0, "reason": "explicit" if metadata.get("explicit") else "deduplicated",
                "signals": {},
            } for node, metadata, _ in reused)
            return {**result, "decisions": decisions,
                    "admitted": int(result.get("admitted") or 0) + len(reused),
                    "deduplicated": len(reused),
                    "created": [node_payload(self.system.graph_db.nodes[node_id])
                                for node_id in created_ids],
                    "reused": [node_payload(node) for node, _, _ in reused],
                    "memory_count": len(self.system.graph_db.nodes)}
        if operation == "observe_assistant_message":
            with contextlib.redirect_stdout(sys.stderr):
                return self._observe_assistant_message(request.get("observation"), request.get("user_text"))
        if operation == "record_task_result":
            with contextlib.redirect_stdout(sys.stderr):
                return self._record_task_result(request.get("task"))
        if operation == "remember_episode":
            from boxagent.infrastructure.memory.visual_episode import store_visual_episode
            with contextlib.redirect_stdout(sys.stderr):
                return store_visual_episode(self.system, request.get("episode"))
        if operation == "remember_narrative":
            checkpoint = request.get("checkpoint")
            if not isinstance(checkpoint, dict):
                raise ValueError("checkpoint must be an object")
            summary = str(checkpoint.get("summary") or "").strip()
            if not summary:
                raise ValueError("checkpoint summary must be non-empty")
            metadata = dict(request.get("metadata") or {})
            metadata.update(source="context_checkpoint",
                            checkpoint=checkpoint)
            with contextlib.redirect_stdout(sys.stderr):
                node = self.system.memory_builder._build_magma(
                    summary, timestamp=datetime.now(timezone.utc),
                    metadata=metadata)
                from boxagent.infrastructure.memory.jev_mem.core.graph_db import NodeType
                node.node_type = NodeType.NARRATIVE
                self.system.save_memory()
            return {"created": [node_payload(node)],
                    "memory_count": len(self.system.graph_db.nodes)}
        if operation == "session_turns":
            scope, session_id = request.get("scope"), request.get("session_id")
            if not isinstance(scope, str) or not isinstance(session_id, str) or not session_id:
                raise ValueError("A consolidation scope and session are required")
            if self._session_sources is None:
                self._index_session_sources()
            turns = [
                turn for node_id in (self._session_sources or {}).get((scope, session_id), ())
                if (turn := session_turn_for_node(
                    self.system.graph_db.get_node(node_id), scope, session_id
                )) is not None
            ]
            turns.sort(key=lambda turn: (turn.timestamp, turn.source_id))
            return {"turns": [asdict(turn) for turn in turns]}
        if operation == "consolidate_session":
            config = self.system.memory_builder.jev_config
            if store is None or not config.use_claims_and_cards:
                raise ValueError("Session consolidation requires use_claims_and_cards")
            plan, supplied = parse_consolidation_request(request.get("plan"), request.get("turns"))
            strict_snapshot = request.get("strict_snapshot") is True
            turns = live_session_turns(
                self.system, plan.scope, plan.session_id, supplied, strict_snapshot=strict_snapshot,
            )
            if not turns:
                return {"turns_updated": 0, "links_created": 0, "claims_upserted": 0,
                        "cards_upserted": 0, "revision": store.revision}
            validated = validate_consolidation_plan(
                plan, turns, require_all_sources=strict_snapshot,
            )
            cap = request.get("max_entity_links_per_node", config.max_entity_links_per_node or 12)
            reembed = request.get("reembed", False)
            if not isinstance(reembed, bool):
                raise ValueError("reembed must be a boolean")
            with contextlib.redirect_stdout(sys.stderr):
                summary = apply_consolidation_plan(
                    self.system, store, validated,
                    max_entity_links_per_node=cap, reembed=reembed,
                )
            if summary["turns_updated"] or summary["links_created"]:
                self._drilldown_index = None
                self._drilldown_signature = ()
            return dict(summary)
        if operation == "query":
            question = request.get("question")
            mode = request.get("mode", "deep")
            scope = request.get("scope")
            structured_mode: object = request.get("structured_mode", "drilldown_raw_only")
            if not isinstance(structured_mode, str) or structured_mode not in {
                "off",
                "prefix_legacy",
                "raw_first_gated",
                "raw_first_drilldown",
                "prefix_drilldown",
                "drilldown_raw_only",
            }:
                raise ValueError("Invalid structured_mode")
            if scope is not None and (not isinstance(scope, str) or not scope.strip()):
                raise ValueError("scope must be non-empty text")
            config = self.system.memory_builder.jev_config
            top_k = request.get("top_k", 5 if mode == "direct" else config.answer_top_k)
            if not isinstance(question, str) or not question.strip():
                raise ValueError("question must be non-empty text")
            if type(top_k) is not int or not 1 <= top_k <= 50:
                raise ValueError("top_k must be between 1 and 50")
            if mode not in {"direct", "deep"}:
                raise ValueError("mode must be direct or deep")
            with contextlib.redirect_stdout(sys.stderr):
                engine = self.direct_query_engine if mode == "direct" else self.system.query_engine
                context, evidence = engine.query(question, top_k=top_k)
            raw_activation = context.metadata.pop("_activation", None)
            published = [node for node in context.anchor_nodes if _published(node)]
            # Aggregate text may also contain traversed neighbors, not just anchors.
            # Keep individually published materials usable after an interrupted write.
            pending = any(not _published(node) for node in self.system.graph_db.nodes.values())
            safe_evidence = evidence if not pending and len(published) == len(context.anchor_nodes) else ""
            result = {"evidence": safe_evidence, "memories": [node_payload(node) for node in published],
                      "trace": {**context.metadata, "mode": mode}}
            support = []
            source_order = []
            graph = self.system.graph_db.nodes
            anchor_keys = [node.node_id for node in published]
            anchor_set = set(anchor_keys)
            records = None
            drilldown_keys: list[str] = []
            hybrid = structured_mode in {
                "raw_first_drilldown", "prefix_drilldown", "drilldown_raw_only",
            }
            preserve_layout = bool(context.metadata.get("temporal_evidence_policy"))
            base = None
            turns = []
            structured_scope = _resolve_scope(scope, published=published, graph=graph)
            scoped_turns: set[str] = set()
            started = time.perf_counter()
            if safe_evidence and published:
                for node in graph.values():
                    turn = dialogue_turn(
                        node.node_id, _enum_value(node.node_type), node.attributes,
                        getattr(node, "timestamp", None), getattr(node, "content_narrative", ""),
                    )
                    if turn is not None:
                        turns.append(turn)
                        if (mode == "direct" or hybrid) and node_scope(node.attributes) == structured_scope:
                            scoped_turns.add(turn.key)
                base = expand_dialogue(
                    question, turns, anchor_keys, safe_evidence, preserve_layout=preserve_layout,
                    exchange_turn_ids=scoped_turns,
                )
            if (not pending and (mode == "direct" or safe_evidence) and store is not None
                    and config.use_claims_and_cards and store.has_entries()
                    and structured_mode != "off"):
                legacy = structured_mode == "prefix_legacy"
                seen = anchor_set | (
                    {turn.key for turn in base.support} if (mode == "direct" or hybrid) and base else set()
                )
                if mode == "direct":
                    records = self._select_structured_records(
                        question, store=store, scope=structured_scope, anchor_ids=seen,
                        require_topical_match=True, max_claims=4, max_cards=2,
                        max_drilldown_nodes=4, hybrid=True,
                    )
                else:
                    records = self._select_structured_records(
                        question, store=store, scope=structured_scope, anchor_ids=seen,
                        require_topical_match=not legacy, max_claims=8 if legacy else 6,
                        max_cards=6 if legacy else 4, max_drilldown_nodes=8 if hybrid else 0,
                        hybrid=hybrid,
                    )
                drilldown_keys = records.drilldown_node_ids
                result["claims"] = [
                    {"claim_id": _inspect_text(row.claim_id), "subject": _inspect_text(row.subject),
                     "predicate": _inspect_text(row.predicate), "value": _inspect_text(row.value),
                     "polarity": row.polarity, "status": row.status,
                     "valid_from": _inspect_text(row.valid_from),
                     "valid_until": _inspect_text(row.valid_until),
                     "source_ids": [_inspect_text(_dia_id(node) or node.node_id) for node in sources]}
                    for row, sources in sorted(records.claims, key=lambda pair: pair[0].status != "active")
                ]
                result["cards"] = [
                    {"card_id": _inspect_text(row.card_id), "session_id": _inspect_text(row.session_id),
                     "date": _inspect_text(row.date), "topic": _inspect_text(row.topic),
                     "person": _inspect_text(row.person), "summary": _inspect_text(row.summary),
                     "source_ids": [_inspect_text(_dia_id(node) or node.node_id) for node in sources]}
                    for row, sources in records.cards
                ]
            if base is not None:
                expanded = base
                if drilldown_keys:
                    expanded = extend_dialogue(
                        base, turns, anchor_keys, drilldown_keys, preserve_layout=preserve_layout,
                        extra_neighbors=0, extra_turn_ids=scoped_turns,
                    )
                support = expanded.support
                source_order = list(expanded.source_order)
                result["evidence"] = expanded.text
                result["trace"]["source_order"] = expanded.source_order
                result["supporting_memories"] = [
                    {"id": turn.key, "type": "EVENT", "content": turn.text[:480],
                     "timestamp": turn.timestamp.isoformat(),
                     "metadata": {"source": turn.source, "session_id": turn.session, "speaker": turn.speaker}}
                    for turn in support]
                trace = result["trace"]
                trace["support_seconds"] = time.perf_counter() - started
                trace["supporting_memory_ids"] = [turn.key for turn in support]
            if mode == "deep":
                support_keys = [turn.key for turn in support]
                drilldown_set = set(drilldown_keys)
                present_keys = set(source_order or support_keys)
                base_keys = [turn.key for turn in base.support] if base is not None else []
                raw_dia_ids = list(dict.fromkeys(
                    source_id for key in (*anchor_keys, *base_keys)
                    if safe_evidence and key not in drilldown_set
                    and (source_id := _evidence_id(graph[key]))
                ))
                expanded_source_dia_ids = list(dict.fromkeys(
                    source_id for key in drilldown_keys
                    if key in present_keys and (source_id := _evidence_id(graph[key]))
                ))
                delivered_raw_dia_ids = list(dict.fromkeys(
                    (*raw_dia_ids, *expanded_source_dia_ids, *(
                        source_id for key in support_keys if (source_id := _evidence_id(graph[key]))
                    ))
                ))
                render_structured = records is not None and structured_mode != "drilldown_raw_only"
                claim_ids = records.claim_ids if render_structured and records else []
                card_ids = records.card_ids if render_structured and records else []
                trace = result["trace"]
                if "retrieved_dia_ids" in trace:
                    trace["anchor_dia_ids"] = trace["retrieved_dia_ids"]
                trace.update(
                    raw_dia_ids=raw_dia_ids,
                    expanded_source_dia_ids=expanded_source_dia_ids,
                    delivered_raw_dia_ids=delivered_raw_dia_ids,
                    claim_cited_dia_ids=claim_ids,
                    card_cited_dia_ids=card_ids,
                    retrieved_dia_ids=list(dict.fromkeys(
                        (*delivered_raw_dia_ids, *claim_ids, *card_ids)
                    )),
                )
                if render_structured and records is not None:
                    result["evidence"] = self._structured_evidence(
                        result["evidence"],
                        records,
                        prefix=structured_mode in {"prefix_legacy", "prefix_drilldown"},
                    )
            if isinstance(raw_activation, dict):
                def _usable(node_id: object) -> bool:
                    return isinstance(node_id, str) and node_id in graph and _published(graph[node_id])

                seed_ids = [nid for nid in raw_activation.get("seed_ids", []) if _usable(nid)]
                visited_order = [nid for nid in raw_activation.get("visited_order", []) if _usable(nid)]
                graph_selected_ids = [nid for nid in raw_activation.get("graph_selected_ids", []) if _usable(nid)]
                support_ids = [turn.key for turn in support if _usable(turn.key)]
                context_ids = (
                    [nid for nid in source_order if _usable(nid)]
                    if source_order
                    else list(dict.fromkeys([*graph_selected_ids, *support_ids]))
                ) if safe_evidence else []
                traversed_edges = [
                    edge for edge in raw_activation.get("traversed_edges", [])
                    if isinstance(edge, dict) and _usable(edge.get("source")) and _usable(edge.get("target"))
                ]
                all_ids = list(dict.fromkeys([
                    *seed_ids, *visited_order, *graph_selected_ids, *support_ids, *context_ids,
                    *(edge["source"] for edge in traversed_edges),
                    *(edge["target"] for edge in traversed_edges),
                ]))
                raw_scores = raw_activation.get("scores") or {}
                raw_paths = raw_activation.get("paths") or {}
                result["activation"] = {
                    "seed_ids": seed_ids,
                    "visited_order": visited_order,
                    "graph_selected_ids": graph_selected_ids,
                    "support_ids": support_ids,
                    "context_ids": context_ids,
                    "scores": {nid: raw_scores[nid] for nid in visited_order if nid in raw_scores},
                    "paths": {
                        nid: [step for step in raw_paths.get(nid, []) if _usable(step)]
                        for nid in visited_order
                    },
                    "traversed_edges": traversed_edges,
                    "top_k": raw_activation.get("top_k", top_k),
                    "graph_node_count": raw_activation.get("graph_node_count", len(graph)),
                    "graph_edge_count": raw_activation.get("graph_edge_count", len(self.system.graph_db.links)),
                    "nodes": [_activation_node_payload(graph[nid]) for nid in all_ids],
                }
            return result
        if operation == "inspect":
            query = request.get("query", "")
            selected_id = request.get("selected_id")
            node_limit = request.get("node_limit", 100)
            edge_limit = request.get("edge_limit", 200)
            if not isinstance(query, str) or len(query) > 500:
                raise ValueError("query must be text with at most 500 characters")
            if selected_id is not None and (not isinstance(selected_id, str)
                                            or not selected_id.strip()
                                            or len(selected_id) > 200):
                raise ValueError("selected_id must be a non-empty ID with at most 200 characters")
            if type(node_limit) is not int or not 1 <= node_limit <= 200:
                raise ValueError("node_limit must be between 1 and 200")
            if type(edge_limit) is not int or not 0 <= edge_limit <= 500:
                raise ValueError("edge_limit must be between 0 and 500")

            graph = self.system.graph_db
            sanitized_nodes = {node_id: inspect_node_payload(node)
                               for node_id, node in graph.nodes.items() if _published(node)}
            sanitized_links = [inspect_link_payload(link) for link in graph.links.values()
                               if link.source_node_id in sanitized_nodes and link.target_node_id in sanitized_nodes]
            node_types, link_types = {}, {}
            for node in sanitized_nodes.values():
                node_types[node["type"]] = node_types.get(node["type"], 0) + 1
            for link in sanitized_links:
                link_types[link["type"]] = link_types.get(link["type"], 0) + 1

            selected_id = selected_id.strip() if isinstance(selected_id, str) else None
            if selected_id and selected_id in sanitized_nodes:
                neighbor_ids = []
                for link in sanitized_links:
                    if link["source"] == selected_id:
                        neighbor_ids.append(link["target"])
                    elif link["target"] == selected_id:
                        neighbor_ids.append(link["source"])
                chosen_ids = [selected_id]
                chosen_ids.extend(node_id for node_id in dict.fromkeys(neighbor_ids)
                                  if node_id in sanitized_nodes and node_id != selected_id)
                chosen_ids = chosen_ids[:node_limit]
                chosen = set(chosen_ids)
                result_links = [link for link in sanitized_links
                                if link["source"] in chosen and link["target"] in chosen
                                and (link["source"] == selected_id or link["target"] == selected_id)]
                matched_count = len(chosen_ids)
            else:
                needle = query.strip().casefold()
                candidates = list(sanitized_nodes.values())
                if needle:
                    candidates = [node for node in candidates if needle in " ".join(
                        str(node.get(key) or "") for key in ("content", "type", "source", "id")
                    ).casefold()]
                candidates.sort(key=lambda node: (node.get("timestamp") or "", node["id"]), reverse=True)
                matched_count = len(candidates)
                chosen_ids = [node["id"] for node in candidates[:node_limit]]
                chosen = set(chosen_ids)
                result_links = [link for link in sanitized_links
                                if link["source"] in chosen and link["target"] in chosen]

            claims, cards, structured_counts = _inspect_structured_records(self.claim_store, graph.nodes)
            return {
                "nodes": [sanitized_nodes[node_id] for node_id in chosen_ids],
                "edges": result_links[:edge_limit],
                "selected_id": selected_id if selected_id in sanitized_nodes else None,
                "claims": claims,
                "cards": cards,
                "statistics": {
                    "node_count": len(sanitized_nodes),
                    "edge_count": len(sanitized_links),
                    "matched_count": matched_count,
                    "node_types": node_types,
                    "link_types": link_types,
                    **structured_counts,
                },
                "truncated": matched_count > len(chosen_ids) or len(result_links) > edge_limit,
            }
        if operation == "forget_episode":
            evidence_id = request.get("evidence_id")
            if not isinstance(evidence_id, str) or not evidence_id.strip() or len(evidence_id) > 160:
                raise ValueError("evidence_id must be a valid source identity")
            ids = [node.node_id for node in self.system.graph_db.nodes.values()
                   if node.attributes.get("source") == "visual_memory"
                   and node.attributes.get("evidence_id") == evidence_id]
            result = self.handle({"operation": "forget", "memory_ids": ids}) if ids else {"deleted": [], "missing": []}
            return {**result, "memory_ids": ids}
        if operation == "forget":
            memory_ids = request.get("memory_ids")
            if (not isinstance(memory_ids, list) or not memory_ids or len(memory_ids) > 50
                    or any(not isinstance(item, str) or not item.strip() or len(item) > 200
                           for item in memory_ids)):
                raise ValueError("memory_ids must contain 1 to 50 non-empty IDs")
            return self._forget(list(dict.fromkeys(item.strip() for item in memory_ids)))
        if operation == "save":
            with contextlib.redirect_stdout(sys.stderr):
                self.system.save_memory()
            return {"saved": True, "memory_count": len(self.system.graph_db.nodes)}
        if operation == "shutdown":
            with contextlib.redirect_stdout(sys.stderr):
                self.system.save_memory()
            return {"stopped": True}
        raise ValueError("unknown operation: " + str(operation))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--backend", choices=("auto", "jev", "mock"), default="auto")
    parser.add_argument("--durable-remember", action="store_true")
    args = parser.parse_args()
    args.cache_dir.mkdir(parents=True, exist_ok=True)
    worker = Worker(
        args.cache_dir.resolve(), args.backend, durable_remember=args.durable_remember,
    )
    for line in sys.stdin:
        request = None
        stop = False
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or "id" not in request:
                raise ValueError("request must be an object with id")
            result = worker.handle(request)
            response = {"id": request["id"], "ok": True, "result": result}
            stop = request.get("operation") == "shutdown"
        except Exception as exc:
            response = {"id": request.get("id") if isinstance(request, dict) else None,
                        "ok": False, "error": {"code": type(exc).__name__, "message": str(exc)}}
            traceback.print_exc(file=sys.stderr)
        print(json.dumps(response, ensure_ascii=False), flush=True)
        if stop:
            break


if __name__ == "__main__":
    main()
