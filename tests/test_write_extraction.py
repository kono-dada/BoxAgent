"""Offline regression checks for bilingual memory writes."""

import sys
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from boxagent.infrastructure.memory.jev_mem.core import jev_mem_policies
from boxagent.infrastructure.memory.jev_mem.core.entity_extraction import (
    extract_entities,
    speaker_names_for_node,
    strip_turn_wrappers,
)
from boxagent.infrastructure.memory.jev_mem.core.graph_db import (
    EventNode,
    LinkType,
    NetworkXGraphDB,
)
from boxagent.infrastructure.memory.jev_mem.core.jev_mem_config import JevMemConfig
from boxagent.infrastructure.memory.jev_mem.core.jev_mem_policies import (
    WritePolicy,
    find_candidates,
)
from boxagent.infrastructure.memory.jev_mem.core.keyword_enrichment import KeywordEnricher


def test_turn_wrappers_and_speaker_names() -> None:
    assert strip_turn_wrappers(
        "[Caroline]: I went camping.\nmelanie: [Image caption: Search Lake Tahoe] "
        "[Search: hiking gloves]"
    ) == "I went camping.\nLake Tahoe"
    assert speaker_names_for_node(
        {"speaker": " caroline ", "role": "assistant"}, "[Hey Caroline]: Hello."
    ) == {"caroline"}
    assert speaker_names_for_node({"role": "melanie"}, "[caroline]: Hi.") == {
        "caroline", "melanie",
    }
    assert speaker_names_for_node(None, "[system]: Greeting") == set()


def test_english_noise_position_and_activity_cues() -> None:
    assert extract_entities("Yeah! Sounds great, Caroline! Thanks.", speaker="Melanie") == [
        "Caroline",
    ]
    assert extract_entities("[Image caption: Search Melanie in Boston]") == ["Boston"]
    assert extract_entities("[Melanie]: I met Melanie and used Neovim.") == ["Neovim"]
    assert extract_entities("Uncertain. Charity Race was in Boston. I visited Boston.") == [
        "Charity Race", "Boston",
    ]
    assert extract_entities(
        "I went camping, tried pottery, and participated in a charity race."
    ) == ["camping", "pottery", "charity race"]
    assert extract_entities("Lake Tahoe. Boston.") == ["Lake Tahoe"]
    assert extract_entities("Boston. I stayed in Boston. I met Dune.", max_entities=1) == ["Boston"]
    assert extract_entities("I tried this and went there.") == []


@pytest.mark.parametrize(("turn", "expected"), [
    ("周末带孩子去黄山露营", {"黄山", "露营"}),
    (
        "最近迷上了陶艺，顺便把开发机换成了 MacBook Pro，主要写 Rust 和 Neovim",
        {"陶艺", "MacBook Pro", "Rust", "Neovim"},
    ),
    ("我平时最爱吃辣子鸡，叫我小陈就行，住在杭州西湖区", {"辣子鸡", "小陈", "杭州西湖区"}),
    ("现在在读《三体》，本地用bge-small-zh和Qwen3", {"三体", "bge-small-zh", "Qwen3"}),
])
def test_chinese_and_mixed_extraction(turn: str, expected: set[str]) -> None:
    assert expected <= set(extract_entities(turn))
    enricher = KeywordEnricher()
    keywords = enricher.extract_keywords(turn)
    bigrams = enricher.extract_bigrams(turn)
    assert any(not term.isascii() for term in keywords)
    assert any(len(term) == 2 and not term.isascii() for term in bigrams)


def test_bidirectional_lexical_enrichment_filters_noise() -> None:
    enricher = KeywordEnricher()
    query = "Yeah! Sounds great. They told you. [Image caption: Search for Rust code]"
    noise = {"yeah", "sounds", "search", "you", "they", "image_caption"}
    for term in enricher.extract_keywords(query):
        assert not set(term.split("_")) & noise
    assert {"work", "home"} <= set(enricher.extract_keywords("I work from home."))
    chinese = "2026年5月12日上周做的陶艺，今天读《三体》"
    assert {"2026年5月12日", "上周", "今天", "陶艺", "三体"} <= set(
        enricher.extract_keywords(chinese)
    )
    query = "我平时周末做什么陶艺？"
    assert "陶艺" in enricher.enrich_query(query).removeprefix(query)
    assert enricher.extract_bigrams("Rust code 和机械键盘")[:1] == ["rust_code"]
    assert enricher.extract_bigrams(chinese, top_n=0) == []


def test_write_config_validates_and_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    assert JevMemConfig().speaker_aware_entity_gating is True
    assert JevMemConfig().max_entity_links_per_node == 0
    monkeypatch.setenv("BOXAGENT_JEV_SPEAKER_AWARE_GATING", "false")
    monkeypatch.setenv("BOXAGENT_JEV_MAX_ENTITY_LINKS", "3")
    config = JevMemConfig.load()
    assert config.speaker_aware_entity_gating is False
    assert config.max_entity_links_per_node == 3
    assert JevMemConfig.load(speaker_aware_entity_gating=True).speaker_aware_entity_gating
    monkeypatch.setenv("BOXAGENT_JEV_MAX_ENTITY_LINKS", "-1")
    with pytest.raises(ValueError, match="max_entity_links_per_node"):
        JevMemConfig.load()
    monkeypatch.setenv("BOXAGENT_JEV_SPEAKER_AWARE_GATING", "maybe")
    with pytest.raises(ValueError, match="BOXAGENT_JEV_SPEAKER_AWARE_GATING"):
        JevMemConfig.load()


def _event(
    node_id: str, entities: list[str], *, speaker: str = "", session: str = "same",
    content: str = "I changed plans.",
) -> EventNode:
    return EventNode(
        node_id=node_id, timestamp=datetime(2026, 11, 29, tzinfo=UTC),
        content_narrative=content,
        attributes={"speaker": speaker, "session_id": session, "entities": entities},
    )


def test_candidates_zero_speaker_bonus() -> None:
    graph = NetworkXGraphDB()
    query = _event("query", ["Hey Caroline", "Melanie", "Boston"], speaker="Caroline")
    speaker_only = _event("a", ["Hey Caroline", "Melanie"], content="[melanie]: I changed plans.")
    neutral = _event("b", ["New York"])
    specific = _event("z", ["Boston"])
    for node in (query, speaker_only, neutral, specific):
        graph.add_node(node)
    memory = SimpleNamespace(graph_db=graph, keyword_enricher=KeywordEnricher())

    # Specific overlap wins despite its later ID. The speaker-only candidate is tied with neutral.
    assert find_candidates(memory, query, 3) == [specific, speaker_only, neutral]
    assert find_candidates(memory, query, 3, speaker_aware_entity_gating=False) == [
        speaker_only, specific, neutral,
    ]
    graph.delete_node(speaker_only.node_id)
    # Move the speaker-only candidate behind the neutral ID to prove it has no positive bonus.
    speaker_only.node_id = "y"
    graph.add_node(speaker_only)
    assert find_candidates(memory, query, 3) == [specific, neutral, speaker_only]


@pytest.fixture
def decision_client(monkeypatch: pytest.MonkeyPatch) -> Mock:
    def relation_questions(index: int, *, infer_identity: bool) -> dict[str, float]:
        scores = {"semantic": 0.8, "causes": 0.0, "caused_by": 0.0}
        if infer_identity:
            scores["entity"] = 0.75 + 0.05 * index
        return scores

    # Keep production question keys at the optional SDK boundary.
    monkeypatch.setitem(
        sys.modules, f"{jev_mem_policies.__package__}.jev_questions",
        SimpleNamespace(relation_questions=relation_questions),
    )

    def evaluate(
        _operation: str, _state: dict[str, object], questions: dict[str, float], *,
        mock_values: dict[str, float],
    ) -> SimpleNamespace:
        assert questions.keys() == mock_values.keys()
        return SimpleNamespace(values=questions, source="stub")

    return Mock(evaluate=Mock(side_effect=evaluate))


def test_relations_infer_identity_for_speaker_matches(decision_client: Mock) -> None:
    query = _event("query", ["Caroline", "Boston"], speaker="Caroline")
    candidate = _event("speaker", ["Caroline"], content="[Hey Caroline]: I read a book.")
    specific = _event("specific", ["Boston"])
    policy = WritePolicy(decision_client, JevMemConfig())
    links = policy.relations(query, [candidate, specific])
    assert links is not None
    by_target = {edge.target_node_id: edge for edge in links if edge.link_type == LinkType.ENTITY}
    assert by_target["speaker"].metadata["origin"] == "stub"
    assert by_target["speaker"].properties["probability"] == pytest.approx(0.75)
    assert by_target["specific"].metadata["origin"] == "exact_identifier"
    assert by_target["specific"].properties["probability"] == 1.0

    legacy = WritePolicy(decision_client, JevMemConfig(speaker_aware_entity_gating=False))
    legacy_links = legacy.relations(query, [candidate])
    assert legacy_links is not None
    assert any(edge.metadata["origin"] == "exact_identifier" for edge in legacy_links)


def test_entity_cap_prioritizes_cross_session_then_probability(decision_client: Mock) -> None:
    query = _event("query", ["Boston", "Neovim"])
    candidates = [
        _event("same", ["Boston"]),
        _event("cross-lower", [], session="previous"),
        _event("cross-exact", ["Neovim"], session="previous"),
        _event("cross-higher", [], session="earlier"),
    ]
    links = WritePolicy(decision_client, JevMemConfig(max_entity_links_per_node=2)).relations(
        query, candidates,
    )
    assert links is not None
    assert [edge.target_node_id for edge in links if edge.link_type == LinkType.ENTITY] == [
        "cross-exact", "cross-higher",
    ]
    assert len([edge for edge in links if edge.link_type == LinkType.SEMANTIC]) == len(candidates)
