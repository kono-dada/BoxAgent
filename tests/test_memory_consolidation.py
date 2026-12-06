"""Offline tests for coordinated session memory checkpoints."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from boxagent.application.memory_consolidation import MemoryConsolidationCoordinator
from boxagent.domain.memory.contracts import BackendRecord
from boxagent.infrastructure.memory.jev_mem.client import JevMemWorker
from boxagent.infrastructure.memory.jev_mem.core import memory_transaction as journal
from boxagent.infrastructure.memory.jev_mem.core.claim_store import ClaimCardStore
from boxagent.infrastructure.memory.jev_mem.core.graph_db import EventNode, Link, LinkType
from boxagent.infrastructure.memory.jev_mem.core.graph_db import NetworkXGraphDB as GraphDB
from boxagent.infrastructure.memory.jev_mem.core.jev_mem_config import JevMemConfig
from boxagent.infrastructure.memory.jev_mem.core.keyword_enrichment import KeywordEnricher
from boxagent.infrastructure.memory.jev_mem.core.session_consolidation import (
    ConsolidationPlan,
    SessionTurn,
    apply_consolidation_plan,
    validate_consolidation_plan,
)
from boxagent.infrastructure.memory.jev_mem.worker import Worker, _SourceIndex
from boxagent.infrastructure.persistence.json_consolidation_state import JsonConsolidationStateStore
from boxagent.infrastructure.persistence.json_memory_jobs import JsonMemoryJobStore


def test_structured_search_requires_a_topic_when_the_query_names_one(tmp_path: Path) -> None:
    store = ClaimCardStore(tmp_path / "claims_cards.json")
    home = store.upsert_claim(
        subject="Ada", predicate="residence", value="Boston", source_ids=["home"],
    )
    hobbies = [
        store.upsert_claim(subject="Ada", predicate="hobby", value=value, source_ids=["hobby"])
        for value in ("camping", "pottery")
    ]
    hobby_card = store.upsert_topic_card(
        session_id="s1", topic="hobbies", person="Ada", summary="Ada makes pottery.",
        entities=["Ada", "pottery"], source_ids=["hobby"],
    )
    home_card = store.upsert_topic_card(
        session_id="s2", topic="address", person="Ada", summary="Ada moved to live in Boston.",
        source_ids=["home"],
    )
    query = "Where does Ada live?"
    assert set(store.query_claims(query)) == {home, *hobbies}
    assert set(store.query_topic_cards(query)) == {home_card, hobby_card}
    assert store.query_claims(query, require_topical_match=True) == [home]
    assert store.query_topic_cards(query, require_topical_match=True) == [home_card]
    assert set(store.query_claims("Ada", require_topical_match=True)) == {home, *hobbies}
    assert store.query_topic_cards("Ada", require_topical_match=True)


def test_claim_validity_orders_late_writes_and_reloads(tmp_path: Path) -> None:
    path = tmp_path / "claims_cards.json"
    store = ClaimCardStore(path)
    assert not store.has_entries()
    assert not path.exists()
    boston = store.upsert_claim(
        subject=" Ada ",
        predicate="Residence",
        value="Boston",
        source_ids=["x"],
        valid_from="2024-01-01",
        recorded_at="2026-11-01T09:00:00Z",
    )
    sf = store.upsert_claim(
        subject="ada",
        predicate="residence",
        value="San Francisco",
        source_ids=["y"],
        valid_from="2026-07-01",
        recorded_at="2026-11-01T10:00:00Z",
    )
    old = store.upsert_claim(
        subject="Ada",
        predicate="residence",
        value="Paris",
        source_ids=["late"],
        valid_from="2023-12-01",
        recorded_at="2026-11-02T09:00:00Z",
    )
    assert sf.supersedes == boston.claim_id
    assert store.claims[boston.claim_id].valid_until == "2026-07-01"
    assert store.claims[boston.claim_id].recorded_at == "2026-11-01T09:00:00Z"
    assert old.status == "superseded" and old.superseded_by == sf.claim_id
    for name in ("camping", "pottery"):
        assert (
            store.upsert_claim(
                subject="Ada",
                predicate="hobby",
                value=name,
                source_ids=[name],
            ).status
            == "active"
        )
    retry = store.upsert_claim(
        subject="ADA",
        predicate="RESIDENCE",
        value="boston",
        source_ids=["x", "other-x"],
        valid_from="2024-01-01",
    )
    assert retry.status == "superseded"
    assert retry.claim_id == boston.claim_id and retry.source_ids == ("x", "other-x")

    reloaded = ClaimCardStore(path)
    assert reloaded.revision == store.revision
    assert reloaded.source_to_claims["other-x"] == {boston.claim_id}
    current = reloaded.query_claims("What is Ada's residence?")
    history = reloaded.query_claims("When did Ada change residence?", include_historical=True)
    assert {claim.value for claim in current} == {"San Francisco", "camping", "pottery"}
    assert {claim.value for claim in history} >= {"Boston", "San Francisco", "Paris"}
    assert reloaded.query_claims("Where do I live?")[0].value == "San Francisco"


def test_forget_removes_only_unsupported_items_and_never_reactivates(tmp_path: Path) -> None:
    store = ClaimCardStore(tmp_path / "claims_cards.json")
    earlier = store.upsert_claim(
        subject="Ada",
        predicate="residence",
        value="Boston",
        source_ids=["a"],
    )
    newer = store.upsert_claim(
        subject="Ada",
        predicate="residence",
        value="San Francisco",
        source_ids=["b"],
    )
    card = store.upsert_topic_card(
        session_id="s",
        topic="pottery",
        person="Ada",
        summary="Pottery class",
        source_ids=["a", "b"],
        entities=["Kiln"],
    )
    merged = store.upsert_topic_card(
        session_id="s",
        topic="Pottery",
        person="ada",
        summary="Pottery class",
        source_ids=["b"],
        entities=["kiln", "Clay"],
    )
    assert merged.card_id == card.card_id and merged.entities == ("Kiln", "Clay")
    gone = store.forget_source("b")
    assert gone == {"removed_claims": [newer.claim_id], "removed_cards": []}
    reopened = ClaimCardStore(store.path)
    assert reopened.claims[earlier.claim_id].status == "superseded"
    assert reopened.claims[earlier.claim_id].superseded_by is None
    assert reopened.query_claims("Where does Ada live?") == []
    assert reopened.cards[card.card_id].source_ids == ("a",)
    assert reopened.forget_source("a")["removed_cards"] == [card.card_id]
    assert not ClaimCardStore(store.path).has_entries()


def test_opposite_polarity_and_qualified_sources(tmp_path: Path) -> None:
    store = ClaimCardStore(tmp_path / "claims_cards.json")
    old = store.upsert_claim(subject="Ada", predicate="hobby", value="pottery", source_ids=["1"])
    new = store.upsert_claim(
        subject="Ada",
        predicate="hobby",
        value="pottery",
        polarity="negative",
        source_ids=["2"],
        qualifiers=("weekend",),
    )
    assert new.supersedes == old.claim_id and new.qualifiers == ("weekend",)
    assert store.claims[old.claim_id].status == "superseded"


@pytest.mark.parametrize(
    ("predicate", "values"),
    [
        ("device", ("laptop", "camera", "tablet")),
        ("diet", ("avoids peanuts", "vegetarian", "vegan")),
        ("relationship_status", ("single", "dating", "married")),
    ],
)
def test_multiple_facts_coexist_until_explicitly_replaced(
    tmp_path: Path,
    predicate: str,
    values: tuple[str, str, str],
) -> None:
    store = ClaimCardStore(tmp_path / "claims_cards.json")
    first = store.upsert_claim(
        subject="Ada",
        predicate=predicate,
        value=values[0],
        source_ids=["first"],
        valid_from="2026-01-01",
    )
    second = store.upsert_claim(
        subject="Ada",
        predicate=predicate,
        value=values[1],
        source_ids=["second"],
        valid_from="2026-02-01",
    )
    assert {claim.value for claim in store.claims.values() if claim.status == "active"} == set(
        values[:2]
    )

    replacement = store.upsert_claim(
        subject="Ada",
        predicate=predicate,
        value=values[2],
        source_ids=["third"],
        valid_from="2026-03-01",
        replaces=True,
    )
    assert replacement.status == "active"
    for prior in (first, second):
        stored = store.claims[prior.claim_id]
        assert stored.status == "superseded" and stored.superseded_by == replacement.claim_id
        assert stored.valid_until == replacement.valid_from


def test_plan_filters_noise_and_hallucinated_sources() -> None:
    turns = [SessionTurn("real", "s", "Ada", "", "[Ada]: I used Neovim.", "D1:1")]
    plan = ConsolidationPlan(
        "default",
        "s",
        {"D1:1": ["Ada", "Hey Ada", "Yeah", "Search", "Neovim", "neovim"], "ghost": ["Phantom"]},
        [
            {
                "subject": "Ada",
                "predicate": "preferred_editor",
                "value": "Neovim",
                "source_ids": ["ghost", "D1:1", "real"],
            },
            {"subject": "Ada", "predicate": "hobby", "value": "Climbing", "source_ids": ["ghost"]},
        ],
        [
            {
                "topic": "editors",
                "person": "Ada",
                "summary": "Uses Neovim",
                "entities": ["Ada", "Neovim"],
                "source_ids": ["D1:1", "ghost"],
            },
            {"topic": "trips", "person": "Ada", "summary": "No source", "source_ids": ["ghost"]},
        ],
    )
    validated = validate_consolidation_plan(plan, turns)
    assert validated.turn_entities == {"real": ["Neovim"]}
    assert [claim["source_ids"] for claim in validated.claims] == [["real"]]
    assert [card["source_ids"] for card in validated.cards] == [["real"]]
    assert validated.cards[0]["entities"] == ["Neovim"]


@pytest.mark.parametrize(
    "subject", ["x" * 41, "我已经换了编辑器。", "Ada uses this editor now.", "Why?"]
)
def test_plan_rejects_sentence_subjects(subject: str) -> None:
    turn = SessionTurn("source", "s1", "Ada", "", "I use Neovim.", "D1:1")
    plan = ConsolidationPlan(
        "default",
        "s1",
        {},
        [
            {
                "subject": subject,
                "predicate": "preferred_editor",
                "value": "Neovim",
                "source_ids": ["D1:1"],
            },
            {
                "subject": "Dr. Ada",
                "predicate": "preferred_editor",
                "value": "Neovim",
                "source_ids": ["D1:1"],
            },
        ],
        [],
    )
    validated = validate_consolidation_plan(plan, [turn])
    assert [claim["subject"] for claim in validated.claims] == ["Dr. Ada"]


def test_plan_backfills_card_entities_and_dates_from_latest_valid_citation() -> None:
    latest = "2026-10-12T23:30:00Z"
    turns = [
        SessionTurn("one", "s1", "Ada", latest, "I use Neovim.", "D1:1"),
        SessionTurn("two", "s1", "Ada", "2026-10-13T01:00:00+05:00", "I make pottery.", "D1:2"),
        SessionTurn("three", "s1", "Ada", "not a date", "I use Neovim again.", "D1:3"),
    ]
    plan = ConsolidationPlan(
        "default",
        "s1",
        {"D1:1": ["Neovim", "Ada"], "two": ["pottery", "neovim"]},
        [
            {
                "subject": "Ada",
                "predicate": "tool",
                "value": "Neovim",
                "source_ids": ["D1:1", "D1:2", "D1:3"],
            }
        ],
        [
            {
                "topic": "Weekly activities",
                "person": "Ada",
                "summary": "Uses Neovim and makes pottery",
                "entities": [],
                "date": "",
                "source_ids": ["D1:1", "D1:2", "D1:3"],
            }
        ],
    )
    validated = validate_consolidation_plan(plan, turns)
    assert validated.claims[0]["valid_from"] == latest
    assert validated.cards[0]["entities"] == ["Neovim", "pottery"]
    assert validated.cards[0]["date"] == "2026-10-12"


def _event(
    node_id: str,
    session: str,
    dia_id: str,
    entities: list[str],
    *,
    scope: str = "default",
    speaker: str = "Ada",
) -> EventNode:
    narrative = f"[{speaker}]: I use Neovim and make pottery."
    return EventNode(
        node_id=node_id,
        timestamp=datetime(2026, 11, 20, tzinfo=UTC),
        content_narrative=narrative,
        attributes={
            "source": "test-dialogue",
            "session_id": session,
            "dia_id": dia_id,
            "speaker": speaker,
            "scope": scope,
            "entities": entities,
        },
    )


class OfflineSystem:
    def __init__(self, cache: Path, *, enabled: bool = True) -> None:
        self.graph_db = GraphDB()
        self.memory_builder = SimpleNamespace(
            cache_dir=cache,
            node_index={},
            index_event=Mock(),
            jev_config=JevMemConfig(use_claims_and_cards=enabled),
            jev=SimpleNamespace(audit=Mock()),
        )
        self.vector_db = Mock(get_vector=Mock(return_value=None), exists=Mock(return_value=False))
        self.trg_memory = SimpleNamespace(keyword_enricher=KeywordEnricher())
        self.query_engine = SimpleNamespace(
            node_index=self.memory_builder.node_index,
            query=self.query,
        )

    def save_memory(self, save_path: str | None = None) -> None:
        if save_path is not None:
            self.memory_builder.cache_dir = Path(save_path)
        cache = self.memory_builder.cache_dir
        cache.mkdir(parents=True, exist_ok=True)
        self.graph_db.save(str(cache / "graph.json"))
        index = {term: sorted(ids) for term, ids in self.memory_builder.node_index.items()}
        (cache / "keyword_index.json").write_text(json.dumps(index), encoding="utf-8")

    def query(self, _question: str, *, top_k: int) -> tuple[SimpleNamespace, str]:
        nodes = list(self.graph_db.nodes.values())[: min(top_k, 1)]
        return SimpleNamespace(
            anchor_nodes=nodes,
            metadata={
                "retrieved_dia_ids": [node.attributes["dia_id"] for node in nodes],
            },
        ), "Existing raw evidence"


def _plan() -> ConsolidationPlan:
    return ConsolidationPlan(
        "default",
        "s1",
        {"D1:1": ["Neovim", "Ada", "Yeah"]},
        [
            {
                "subject": "Ada",
                "predicate": "preferred_editor",
                "value": "Neovim",
                "source_ids": ["D1:1"],
            }
        ],
        [
            {
                "topic": "editors",
                "person": "Ada",
                "summary": "Ada uses the Neovim editor",
                "source_ids": ["D1:1"],
            }
        ],
    )


@pytest.mark.parametrize(
    ("replaces", "supersedes"), [("true", True), (" updated ", True), (" FALSE ", False)]
)
def test_consolidation_coerces_replacement_strings(
    tmp_path: Path,
    replaces: str,
    supersedes: bool,
) -> None:
    system = OfflineSystem(tmp_path)
    system.graph_db.add_node(_event("source", "s1", "D1:1", []))
    store = ClaimCardStore(tmp_path / "claims_cards.json")
    old = store.upsert_claim(
        subject="Ada",
        predicate="hobby",
        value="camping",
        source_ids=["old"],
        valid_from="2026-01-01",
    )
    plan = ConsolidationPlan(
        "default",
        "s1",
        {},
        [
            {
                "subject": "Ada",
                "predicate": "hobby",
                "value": "pottery",
                "replaces": replaces,
                "source_ids": ["D1:1"],
            },
        ],
        [],
    )
    apply_consolidation_plan(system, store, plan)
    new = next(claim for claim in store.claims.values() if claim.value == "pottery")
    assert new.supersedes == (old.claim_id if supersedes else None)
    assert store.claims[old.claim_id].status == ("superseded" if supersedes else "active")


def test_consolidation_backfills_effective_time_for_late_claims(tmp_path: Path) -> None:
    system = OfflineSystem(tmp_path)
    newer = _event("new", "s1", "D1:2", [])
    older = _event("old", "s1", "D1:1", [])
    older.timestamp = datetime(2026, 10, 1, tzinfo=UTC)
    for node in (newer, older):
        system.graph_db.add_node(node)
    store = ClaimCardStore(tmp_path / "claims_cards.json")
    plan = ConsolidationPlan(
        "default",
        "s1",
        {},
        [
            {"subject": "Ada", "predicate": "residence", "value": "杭州", "source_ids": ["D1:2"]},
            {"subject": "Ada", "predicate": "residence", "value": "苏州", "source_ids": ["D1:1"]},
        ],
        [],
    )
    apply_consolidation_plan(system, store, plan)
    active = next(claim for claim in store.claims.values() if claim.value == "杭州")
    historical = next(claim for claim in store.claims.values() if claim.value == "苏州")
    assert active.valid_from == newer.timestamp.isoformat() and active.status == "active"
    assert historical.valid_from == older.timestamp.isoformat()
    assert historical.status == "superseded" and historical.superseded_by == active.claim_id


def test_apply_keeps_ids_and_reuses_cross_session_links(tmp_path: Path) -> None:
    system = OfflineSystem(tmp_path)
    anchor = _event("anchor", "s1", "D1:1", ["Ada"])
    same = _event("a-same", "s1", "D1:2", ["Neovim"])
    cross = _event("z-cross", "s2", "D2:1", ["neovim"])
    speaker = _event("only-name", "s2", "D2:2", ["Ada"])
    external = _event("other-scope", "s2", "D2:3", ["Neovim"], scope="other")
    for node in (anchor, same, cross, speaker, external):
        system.graph_db.add_node(node)
    store = ClaimCardStore(tmp_path / "claims_cards.json")

    summary = apply_consolidation_plan(system, store, _plan(), max_entity_links_per_node=1)
    assert summary["turns_updated"] == summary["links_created"] == 1
    assert summary["claims_upserted"] == summary["cards_upserted"] == 1
    assert system.graph_db.get_node("anchor") is anchor
    assert anchor.attributes["dia_id"] == "D1:1" and anchor.attributes["entities"] == ["Neovim"]
    assert system.query_engine.node_index["neovim"] == {"anchor"}
    assert [node.node_id for node, _ in system.graph_db.iter_neighbors("anchor")] == ["z-cross"]
    assert len(ClaimCardStore(store.path).claims) == 1
    first_ids = set(system.graph_db.links)
    again = apply_consolidation_plan(system, store, _plan(), max_entity_links_per_node=1)
    assert again == {**dict.fromkeys(summary, 0), "revision": summary["revision"]}
    assert set(system.graph_db.links) == first_ids


def test_consolidation_replaces_session_cards_and_reindexes_sources(tmp_path: Path) -> None:
    system = OfflineSystem(tmp_path)
    system.graph_db.add_node(_event("anchor", "s1", "D1:1", ["Neovim"]))
    path = tmp_path / "claims_cards.json"
    store = ClaimCardStore(path)
    previous = store.upsert_topic_card(
        session_id="s1", topic="Editors", person="Ada", summary="Previous summary",
        source_ids=["old-source"], recorded_at="2026-10-01T00:00:00Z",
    )
    stale = store.upsert_topic_card(
        session_id="s1", topic="Overlapping editors", person="Ada", summary="Redundant card",
        source_ids=["stale-source"],
    )
    keep = [
        store.upsert_topic_card(
            scope=scope, session_id=session, topic="Editors", person="Ada",
            summary="Preserve this card", source_ids=["other-source"],
        )
        for scope, session in (("default", "s2"), ("other", "s1"))
    ]
    result = apply_consolidation_plan(system, store, _plan())
    assert result["cards_upserted"] == 1
    assert stale.card_id not in store.cards
    current = store.cards[previous.card_id]
    assert current.recorded_at == previous.recorded_at
    assert current.source_ids == ("anchor",)
    assert {"old-source", "stale-source"}.isdisjoint(store.source_to_cards)
    assert [store.cards[card.card_id] for card in keep] == keep
    assert ClaimCardStore(path).cards == store.cards
    revision = store.revision
    assert apply_consolidation_plan(system, store, _plan())["cards_upserted"] == 0
    assert store.revision == revision


def test_apply_merges_grounded_entities_into_keywords_and_postings(tmp_path: Path) -> None:
    system = OfflineSystem(tmp_path)
    anchor = _event("anchor", "s1", "D1:1", [])
    anchor.content_narrative = "[Ada]: The workshop has hand-carved pottery."
    anchor.attributes["keywords"] = ["LegacyTag", "POTTERY", "legacytag"]
    system.graph_db.add_node(anchor)
    store = ClaimCardStore(tmp_path / "claims_cards.json")
    terms = ["pottery", "hand-carved pottery"]
    plan = ConsolidationPlan("default", "s1", {"D1:1": terms}, [], [])

    summary = apply_consolidation_plan(system, store, plan)

    merged = anchor.attributes["keywords"]
    assert summary["turns_updated"] == 1 and anchor.attributes["entities"] == terms
    assert merged[:3] == ["LegacyTag", "POTTERY", "hand-carved pottery"]
    assert {"hand", "carved", "workshop"} <= set(merged)
    assert len(merged) == len({term.casefold() for term in merged})
    assert system.query_engine.node_index["hand-carved pottery"] == {"anchor"}
    assert apply_consolidation_plan(system, store, plan)["turns_updated"] == 0


def test_entity_links_skip_hubs_and_respect_existing_active_degrees(tmp_path: Path) -> None:
    system = OfflineSystem(tmp_path)
    for i in range(20):
        labels = ["Ubiquitous"]
        if i in (1, 2):
            labels.append("Neovim")
        system.graph_db.add_node(_event(str(i), "s1" if i == 0 else "other", f"D1:{i + 1}", labels))
    existing = Link(source_node_id="1", target_node_id="3", link_type=LinkType.ENTITY)
    system.graph_db.add_link(existing)
    plan = ConsolidationPlan("default", "s1", {"0": ["Ubiquitous", "Neovim"]}, [], [])
    store = ClaimCardStore(tmp_path / "claims_cards.json")
    summary = apply_consolidation_plan(system, store, plan, max_entity_links_per_node=1)
    assert summary["links_created"] == 1
    assert [node.node_id for node, _ in system.graph_db.iter_neighbors("0")] == ["2"]
    assert system.graph_db.get_link(existing.link_id) is existing


def _worker(system: OfflineSystem, cache: Path) -> Worker:
    worker = object.__new__(Worker)
    worker.cache_dir = cache
    worker.system = system
    worker.claim_store = ClaimCardStore(cache / "claims_cards.json")
    worker.direct_query_engine = system.query_engine
    return worker


def test_inspect_includes_grounded_claim_history_and_cards(tmp_path: Path) -> None:
    system = OfflineSystem(tmp_path)
    for node_id, alias in (
        ("original", "D1:1"), ("correction", "D2:1"), ("other-a", "D3:1"), ("other-b", "D3:1"),
    ):
        system.graph_db.add_node(_event(node_id, "s1", alias, []))
    pending = _event("pending", "s2", "D4:1", [])
    pending.attributes["source_episode_status"] = "pending"
    system.graph_db.add_node(pending)
    worker = _worker(system, tmp_path)
    store = worker.claim_store
    assert store is not None
    original = store.upsert_claim(
        subject="用户", predicate="nickname", value="李勇", source_ids=["D1:1"],
        valid_from="2026-11-20",
    )
    correction = store.upsert_claim(
        subject="用户", predicate="nickname", value="Leon", source_ids=["correction", "D2:1"],
        valid_from="2026-12-01",
    )
    card = store.upsert_topic_card(
        session_id="s1", topic="称呼", person="用户", summary="常用英文名。 " + "甲" * 8100,
        entities=["Leon", "token: sample-secret"], source_ids=["D2:1"],
    )
    store.upsert_claim(
        subject="用户", predicate="hobby", value="unpublished",
        source_ids=["D3:1", "D4:1", "unknown"],
    )
    store.upsert_topic_card(
        scope="elsewhere", session_id="s1", topic="In another scope", person="用户",
        summary="Scope mismatch", source_ids=["D2:1"],
    )

    request = {"operation": "inspect", "node_limit": 1}
    snapshot = worker.handle(request)
    assert len(snapshot["nodes"]) == 1
    claims = snapshot["claims"]
    assert [(row["value"], row["status"]) for row in claims] == [
        ("Leon", "active"), ("李勇", "superseded"),
    ]
    assert claims[0]["supersedes"] == original.claim_id
    assert claims[1]["superseded_by"] == correction.claim_id
    assert claims[0]["source_ids"] == ["correction", "D2:1"]
    assert [row["resolved_source_ids"] for row in claims] == [["correction"], ["original"]]
    assert len(snapshot["cards"]) == 1
    assert snapshot["cards"][0]["card_id"] == card.card_id
    assert snapshot["cards"][0]["resolved_source_ids"] == ["correction"]
    assert len(snapshot["cards"][0]["summary"]) == 8000
    assert snapshot["cards"][0]["entities"] == ["Leon", "[敏感信息已删除]"]
    counts = snapshot["statistics"]
    assert (counts["claim_count"], counts["active_claim_count"], counts["card_count"]) == (2, 1, 1)

    worker.handle({"operation": "forget", "memory_ids": ["correction"]})
    after = worker.handle(request)
    assert [(row["value"], row["status"]) for row in after["claims"]] == [("李勇", "superseded")]
    assert after["claims"][0]["superseded_by"] is None
    assert after["cards"] == []
    assert after["statistics"]["active_claim_count"] == after["statistics"]["card_count"] == 0


def test_structured_inspect_totals_include_records_above_display_limit(tmp_path: Path) -> None:
    system = OfflineSystem(tmp_path)
    system.graph_db.add_node(_event("anchor", "s1", "D1:1", []))
    worker = _worker(system, tmp_path)
    store = worker.claim_store
    assert store is not None
    with store.batch():
        for index in range(201):
            store.upsert_claim(
                subject="用户", predicate="hobby", value=str(index), source_ids=["anchor"],
            )
            store.upsert_topic_card(
                session_id="s1", topic=str(index), person="用户", summary="Test topic",
                source_ids=["anchor"],
            )

    snapshot = worker.handle({"operation": "inspect"})
    assert len(snapshot["claims"]) == len(snapshot["cards"]) == 200
    counts = snapshot["statistics"]
    assert (counts["claim_count"], counts["active_claim_count"], counts["card_count"]) == (
        201, 201, 201,
    )


def test_worker_roundtrip_and_scoped_forget(tmp_path: Path) -> None:
    system = OfflineSystem(tmp_path)
    peer = _event("peer", "s2", "D2:1", ["Neovim"])
    anchor = _event("anchor", "s1", "D1:1", [])
    system.graph_db.add_node(peer)
    system.graph_db.add_node(anchor)
    worker = _worker(system, tmp_path)
    request = {
        "operation": "consolidate_session",
        "plan": asdict(_plan()),
        "turns": [asdict(SessionTurn("anchor", "s1", "Ada", "", "", "D1:1"))],
    }
    query = {"operation": "query", "question": "Which editor does Ada use?", "mode": "deep"}
    before = worker.handle(query)
    assert before["evidence"] == "Existing raw evidence"
    assert not worker.claim_store.path.exists()
    installed = worker.handle(request)
    assert installed["links_created"] == 1
    enriched = worker.handle(query)
    assert "Active Structured Claims" not in enriched["evidence"]
    assert "Cross-Session Topic Summary" not in enriched["evidence"]
    assert enriched["evidence"].startswith(before["evidence"])
    assert "make pottery." in enriched["evidence"]
    assert enriched["trace"]["raw_dia_ids"] == ["D2:1"]
    assert enriched["trace"]["expanded_source_dia_ids"] == ["D1:1"]
    assert enriched["trace"]["delivered_raw_dia_ids"] == ["D2:1", "D1:1"]
    assert enriched["trace"]["retrieved_dia_ids"] == ["D2:1", "D1:1"]
    raw_first = worker.handle({**query, "structured_mode": "raw_first_drilldown"})
    assert raw_first["evidence"].startswith(before["evidence"])
    assert raw_first["evidence"].index("make pottery.") < raw_first["evidence"].index(
        "Active Structured Claims:"
    )
    assert "Cross-Session Topic Summary:" in raw_first["evidence"]
    assert raw_first["trace"]["claim_cited_dia_ids"] == ["D1:1"]
    assert raw_first["trace"]["card_cited_dia_ids"] == ["D1:1"]
    assert raw_first["trace"]["retrieved_dia_ids"] == ["D2:1", "D1:1"]
    prefix = worker.handle({**query, "structured_mode": "prefix_legacy"})
    assert prefix["evidence"].startswith("Active Structured Claims:")
    assert prefix["evidence"].endswith("Existing raw evidence")
    assert prefix["trace"]["expanded_source_dia_ids"] == []
    prefix_drill = worker.handle({**query, "structured_mode": "prefix_drilldown"})
    assert prefix_drill["evidence"].startswith("Active Structured Claims:")
    assert "make pottery." in prefix_drill["evidence"]
    assert prefix_drill["trace"]["expanded_source_dia_ids"] == ["D1:1"]
    assert prefix_drill["trace"]["delivered_raw_dia_ids"] == ["D2:1", "D1:1"]
    assert prefix_drill["trace"]["claim_cited_dia_ids"] == ["D1:1"]
    assert prefix_drill["trace"]["card_cited_dia_ids"] == ["D1:1"]
    gated = worker.handle({**query, "structured_mode": "raw_first_gated"})
    assert gated["evidence"].startswith("Existing raw evidence\n\nActive Structured Claims:")
    assert gated["trace"]["delivered_raw_dia_ids"] == ["D2:1"]
    off = worker.handle({**query, "structured_mode": "off"})
    assert off["evidence"] == before["evidence"]
    assert off["trace"]["retrieved_dia_ids"] == ["D2:1"]
    direct = worker.handle({**query, "mode": "direct"})
    assert "Active Structured Claims" not in direct["evidence"]
    assert [item["id"] for item in direct["supporting_memories"]] == ["anchor"]
    assert [(row["value"], row["status"], row["source_ids"]) for row in direct["claims"]] == [
        ("Neovim", "active", ["D1:1"]),
    ]
    assert [(row["topic"], row["source_ids"]) for row in direct["cards"]] == [
        ("editors", ["D1:1"]),
    ]
    assert "retrieved_dia_ids" in direct["trace"] and "raw_dia_ids" not in direct["trace"]
    assert "claims" not in worker.handle({**query, "mode": "direct", "structured_mode": "off"})

    system.graph_db.add_node(_event("other-source", "s1", "D1:1", [], scope="other"))
    worker.claim_store.upsert_topic_card(
        scope="other",
        session_id="s1",
        topic="Preserve",
        person="Ada",
        summary="Unrelated scoped card",
        source_ids=["D1:1"],
    )
    deleted = worker.handle({"operation": "forget", "memory_ids": ["anchor"]})
    assert deleted["claims_removed"] == deleted["cards_removed"] == 1
    assert not system.graph_db.links and not system.graph_db.get_node("anchor")
    assert len(ClaimCardStore(worker.claim_store.path).cards) == 1
    assert worker.handle(request)["cards_upserted"] == 0
    assert worker.handle(query)["evidence"] == before["evidence"]


def test_drilldown_only_recovers_live_in_scope_turns(tmp_path: Path) -> None:
    system = OfflineSystem(tmp_path)
    original = _event("peer", "s2", "D2:1", [])
    cited = _event("anchor", "s1", "D1:1", [])
    cited.content_narrative = "Exact archived words. " + "detail " * 75 + "Last word."
    other = _event("other", "s1", "D1:2", [], scope="private")
    other.content_narrative = "Out of scope turn in the same dialogue window."
    for node in (original, cited, other):
        system.graph_db.add_node(node)
    worker = _worker(system, tmp_path)
    worker.claim_store.upsert_claim(
        subject="Ada", predicate="preferred_editor", value="Neovim",
        source_ids=["D1:2", "D1:1", "deleted-id"],
    )
    worker.claim_store.upsert_topic_card(
        session_id="s1", person="Ada", topic="editor", summary="A supported choice.",
        source_ids=["anchor", "other"],
    )
    query = {
        "operation": "query", "mode": "deep", "scope": "default",
        "question": "Which editor does Ada use?", "structured_mode": "raw_first_drilldown",
    }
    result = worker.handle(query)
    assert cited.content_narrative in result["evidence"]
    assert other.content_narrative not in result["evidence"]
    assert result["trace"]["expanded_source_dia_ids"] == ["D1:1"]
    assert result["trace"]["claim_cited_dia_ids"] == ["D1:1"]
    assert result["trace"]["card_cited_dia_ids"] == ["D1:1"]
    assert [row["id"] for row in result["supporting_memories"]] == ["anchor"]
    worker.handle({"operation": "forget", "memory_ids": ["anchor"]})
    after = worker.handle(query)
    assert cited.content_narrative not in after["evidence"]
    assert after["trace"]["expanded_source_dia_ids"] == []
    assert after["trace"]["retrieved_dia_ids"] == ["D2:1"]
    with pytest.raises(ValueError, match="structured_mode"):
        worker.handle({**query, "structured_mode": []})


def test_semantic_drilldown_recovers_a_paraphrase_and_blocks_unrelated_people(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    system = OfflineSystem(tmp_path)
    original = _event("peer", "s2", "D2:1", [])
    purchase = _event("purchase", "s1", "D1:1", [])
    purchase.content_narrative = "I picked up a pair of slippers yesterday."
    irrelevant = _event("irrelevant", "s3", "D3:1", [])
    irrelevant.content_narrative = "I tend my garden on weekends."
    other = _event("other", "s4", "D4:1", [], speaker="Bea")
    other.content_narrative = "I purchased wool socks."
    for node in (original, purchase, irrelevant, other):
        system.graph_db.add_node(node)
    worker = _worker(system, tmp_path)
    for subject, value, source in (
        ("Ada", "slippers", "purchase"), ("Ada", "garden", "irrelevant"),
        ("Bea", "wool socks", "other"),
    ):
        worker.claim_store.upsert_claim(
            subject=subject, predicate="possession", value=value, source_ids=[source],
        )

    def similarities(
        index: _SourceIndex, question: str, rows: list[int],
    ) -> list[tuple[float, float]]:
        assert question == "What did Ada purchase?"
        keys = [index.pairs[i].node.node_id for i in rows]
        assert "other" not in keys
        return [(0.75 if key == "purchase" else 0.10, 0.0) for key in keys]

    monkeypatch.setattr(_SourceIndex, "_semantic_scores", similarities)
    result = worker.handle({
        "operation": "query", "question": "What did Ada purchase?", "structured_mode": (
            "drilldown_raw_only"
        ),
    })
    assert result["trace"]["expanded_source_dia_ids"] == ["D1:1"]
    assert purchase.content_narrative in result["evidence"]
    assert irrelevant.content_narrative not in result["evidence"]


@pytest.mark.parametrize(
    ("speaker", "question", "source_text"),
    [
        ("Ada", "Which shoes did Ada buy?", "I bought running shoes yesterday."),
        ("小陈", "小陈买了哪种鞋子？", "上星期买了一双轻便的鞋子。"),
    ],
)
def test_drilldown_uses_source_text_when_the_record_label_differs(
    tmp_path: Path, speaker: str, question: str, source_text: str,
) -> None:
    system = OfflineSystem(tmp_path)
    original = _event("peer", "s2", "D2:1", [], speaker=speaker)
    cited = _event("cited", "s1", "D1:1", [], speaker=speaker)
    cited.content_narrative = source_text
    for node in (original, cited):
        system.graph_db.add_node(node)
    worker = _worker(system, tmp_path)
    worker.claim_store.upsert_claim(
        subject=speaker, predicate="possession", value="clothing", source_ids=["cited"],
    )
    assert not worker.claim_store.query_claims(question, require_topical_match=True)
    result = worker.handle({"operation": "query", "question": question})
    assert result["trace"]["delivered_raw_dia_ids"] == ["D2:1", "D1:1"]
    assert source_text in result["evidence"]


def test_publish_memory_checkpoint_installs_all_views(tmp_path: Path) -> None:
    class CheckpointSystem(OfflineSystem):
        def save_memory(self, save_path: str | None = None) -> None:
            super().save_memory(save_path)
            vectors = self.memory_builder.cache_dir / "vectors"
            vectors.mkdir()
            (vectors / "fixture.json").write_text("[1.0, 0.0]", encoding="utf-8")

    system = CheckpointSystem(tmp_path)
    system.graph_db.add_node(_event("anchor", "s1", "D1:1", ["pottery"]))
    system.memory_builder.node_index["pottery"] = {"anchor"}
    store = ClaimCardStore(tmp_path / "claims_cards.json")
    claim = store.upsert_claim(
        subject="Ada", predicate="hobby", value="pottery", source_ids=["anchor"],
    )

    journal.publish_memory_checkpoint(system, store)

    graph = GraphDB()
    graph.load(str(tmp_path / "graph.json"))
    assert graph.nodes["anchor"].attributes["dia_id"] == "D1:1"
    assert json.loads((tmp_path / "keyword_index.json").read_text()) == {"pottery": ["anchor"]}
    assert json.loads((tmp_path / "vectors" / "fixture.json").read_text()) == [1.0, 0.0]
    assert ClaimCardStore(store.path).query_claims("pottery") == [claim]
    assert system.memory_builder.cache_dir == tmp_path
    assert not (tmp_path / ".session-memory-staging").exists()
    assert not (tmp_path / ".session-memory-pending").exists()


def test_failed_stage_rolls_back_and_committed_stage_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    system = OfflineSystem(tmp_path)
    anchor = _event("anchor", "s1", "D1:1", ["Ada"])
    system.graph_db.add_node(anchor)
    system.save_memory()
    original = (tmp_path / "graph.json").read_bytes()
    store = ClaimCardStore(tmp_path / "claims_cards.json")
    with monkeypatch.context() as patch:
        patch.setattr(store, "save", Mock(side_effect=OSError("stage write failed")))
        with pytest.raises(OSError, match="stage write failed"):
            apply_consolidation_plan(system, store, _plan())
    assert not store.has_entries() and store.revision == 0
    assert anchor.attributes["entities"] == ["Ada"]
    assert system.memory_builder.node_index == {}
    assert (tmp_path / "graph.json").read_bytes() == original

    replace = os.replace

    def fail_install(source: Path, destination: Path) -> None:
        if Path(destination) == tmp_path / "graph.json":
            raise OSError("install failed")
        replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(journal.os, "replace", fail_install)
        with pytest.raises(journal.PendingMemoryCommit):
            apply_consolidation_plan(system, store, _plan())
    journal.recover_memory_transaction(tmp_path)
    reloaded = GraphDB()
    reloaded.load(str(tmp_path / "graph.json"))
    assert reloaded.nodes["anchor"].attributes["entities"] == ["Neovim"]
    assert ClaimCardStore(tmp_path / "claims_cards.json").has_entries()


def test_client_serializes_the_plan_and_checks_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOXAGENT_JEV_USE_CLAIMS_CARDS", "true")
    client = JevMemWorker(backend="mock")
    assert client._environment()["BOXAGENT_JEV_USE_CLAIMS_CARDS"] == "true"
    assert JevMemConfig.load().use_claims_and_cards
    assert not JevMemConfig().use_claims_and_cards
    response = {
        "turns_updated": 1,
        "links_created": 0,
        "claims_upserted": 1,
        "cards_upserted": 1,
        "revision": 2,
    }
    request = AsyncMock(return_value=response)
    monkeypatch.setattr(client, "_request", request)
    turn = SessionTurn("anchor", "s1", "Ada", "", "", "D1:1")
    assert asyncio.run(client.consolidate_session(_plan(), [turn])) == response
    request.assert_awaited_once_with(
        "consolidate_session",
        plan=asdict(_plan()),
        turns=[asdict(turn)],
        reembed=False,
    )


@pytest.mark.parametrize("record_type", ["card", "claim"])
def test_summary_nominates_a_source_independently_and_respects_liveness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record_type: str,
) -> None:
    """A strong paraphrase can nominate a source even without a joint or lexical hit."""
    system = OfflineSystem(tmp_path)
    worker = _worker(system, tmp_path)
    for key, scope, person in (
        ("peer", "default", "Ada"), ("cited", "default", "Ada"),
        ("noise", "default", "Ada"), ("unrelated", "default", "Bea"),
        ("private", "another", "Ada"),
    ):
        node = _event(key, key, key, [], scope=scope, speaker=person)
        node.content_narrative = f"Verbatim {key}."
        system.graph_db.add_node(node)
        if key == "peer":
            continue
        if record_type == "card":
            worker.claim_store.upsert_topic_card(
                session_id=key, person=person, topic="Dispatch", summary="Parcel shipped.",
                source_ids=[key],
            )
        else:
            worker.claim_store.upsert_claim(
                subject=person, predicate="delivery", value=key, source_ids=[key],
            )

    def scores(
        index: _SourceIndex, question: str, rows: list[int],
    ) -> list[tuple[float, float]]:
        keys = [index.pairs[i].node.node_id for i in rows]
        assert "private" not in keys and "unrelated" not in keys
        return [(0.05, 0.7 if key == "cited" else 0.28) for key in keys]

    monkeypatch.setattr(_SourceIndex, "_semantic_scores", scores)
    request = {
        "operation": "query", "scope": "default", "structured_mode": "drilldown_raw_only",
        "question": "What happened to Ada's consignment?",
    }
    first = worker.handle(request)
    assert first["trace"]["expanded_source_dia_ids"] == ["cited"]
    assert "Verbatim cited." in first["evidence"]
    worker.handle({"operation": "forget", "memory_ids": ["cited"]})
    after = worker.handle(request)
    assert not after["trace"]["expanded_source_dia_ids"]
    assert "Verbatim cited." not in after["evidence"]


@pytest.mark.parametrize("delete_all", [False, True])
def test_delayed_product_consolidation_cannot_revive_forgotten_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delete_all: bool,
) -> None:
    system = OfflineSystem(tmp_path)
    for node in (_event("removed", "s1", "D1:1", []),
                 _event("survivor", "s1", "D1:2", []),
                 _event("peer", "s2", "D2:1", ["Neovim", "pottery"])):
        system.graph_db.add_node(node)
    worker = _worker(system, tmp_path)
    entered, release = threading.Event(), threading.Event()

    class Extractor:
        def extract_session(
            self, turns: Sequence[SessionTurn], *, scope: str, session_id: str,
        ) -> ConsolidationPlan:
            assert {turn.source_id for turn in turns} == {"removed", "survivor"}
            entered.set()
            assert release.wait(2)
            return ConsolidationPlan(
                scope, session_id, {"removed": ["pottery"], "survivor": ["Neovim"]}, [
                    {"subject": "Ada", "predicate": "hobby", "value": "pottery",
                     "source_ids": ["removed"]},
                    {"subject": "Ada", "predicate": "preferred_editor", "value": "Neovim",
                     "source_ids": ["survivor"]},
                ], [
                    {"topic": "pottery", "person": "Ada", "summary": "Makes pottery.",
                     "source_ids": ["removed"]},
                    {"topic": "mixed", "person": "Ada", "summary": "Makes pottery and uses Neovim.",
                     "source_ids": ["removed", "survivor"]},
                    {"topic": "editor", "person": "Ada", "summary": "Uses Neovim.",
                     "source_ids": ["survivor"]},
                ],
            )

    async def scenario() -> None:
        client = JevMemWorker(command=["unused"], cache_dir=tmp_path)
        commits: list[BackendRecord] = []

        async def exchange(operation: str, **payload: object) -> BackendRecord:
            async with client.lock:
                result = worker.handle({"operation": operation, **payload})
                if operation == "consolidate_session":
                    commits.append(result)
                return result

        monkeypatch.setattr(client, "_exchange", exchange)
        jobs = JsonMemoryJobStore(tmp_path)
        await jobs.start()
        coordinator = MemoryConsolidationCoordinator(
            client, jobs, JsonConsolidationStateStore(tmp_path / "scheduler.json"),
            extractor=Extractor(), extractor_model="deepseek-flash", prompt_version="v1",
            idle_seconds=0.001, min_turns=2, log=Mock(),
        )
        await coordinator.start()
        try:
            await coordinator.notify_session_activity("s1")
            assert await asyncio.to_thread(entered.wait, 1)
            assert not client.lock.locked()
            removed_ids = ["removed", "survivor"] if delete_all else ["removed"]
            response = await asyncio.wait_for(client.forget(removed_ids), 1)
            assert len(response["deleted"]) == len(removed_ids)
            release.set()
            await asyncio.wait_for(coordinator.drain_active(), 2)
            assert len(commits) == 1
            store = ClaimCardStore(worker.claim_store.path)
            reappeared = sum(source_id in system.graph_db.nodes for source_id in removed_ids)
            reappeared += sum(
                bool(set(row.source_ids).intersection(removed_ids))
                for row in [*store.claims.values(), *store.cards.values()]
            )
            reappeared += sum(
                bool({link.source_node_id, link.target_node_id}.intersection(removed_ids))
                for link in system.graph_db.links.values()
            )
            assert reappeared == 0
            if delete_all:
                assert commits[0] == dict.fromkeys(commits[0], 0)
                assert not store.claims and not store.cards and not system.graph_db.links
            else:
                assert {row.value for row in store.claims.values()} == {"Neovim"}
                assert {row.topic for row in store.cards.values()} == {"editor"}
                assert {node.node_id for node, _ in system.graph_db.iter_neighbors("survivor")} == {
                    "peer"
                }
            remaining = await client.session_turns("default", "s1")
            assert [turn.source_id for turn in remaining] == ([] if delete_all else ["survivor"])
        finally:
            release.set()
            await coordinator.close()

    asyncio.run(scenario())


def test_session_index_admits_a_reused_node_after_successful_delivery_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    system = OfflineSystem(tmp_path)
    worker = _worker(system, tmp_path)
    worker._index_session_sources()
    event = _event("stored", "s1", "D1:1", [])
    event.attributes["source_event_id"] = "raw-event"

    def build(_observations: object) -> dict[str, int]:
        system.graph_db.add_node(event)
        return {"admitted": 1}

    monkeypatch.setattr(system, "build_memory_from_conversation", build, raising=False)
    monkeypatch.setattr(
        worker, "save_remember_checkpoint",
        Mock(side_effect=[OSError("disk temporarily busy"), None]),
    )
    remember = {"operation": "remember", "observations": [
        {"content": event.content_narrative, "metadata": {"source_event_id": "raw-event"}},
    ]}
    snapshot = {"operation": "session_turns", "session_id": "s1", "scope": "default"}

    with pytest.raises(OSError):
        worker.handle(remember)
    assert worker.handle(snapshot)["turns"] == []
    assert worker.handle(remember)["deduplicated"] == 1
    assert [row["source_id"] for row in worker.handle(snapshot)["turns"]] == ["stored"]
