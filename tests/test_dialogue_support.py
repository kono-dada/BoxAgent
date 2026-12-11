import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from boxagent.application.memory import MemoryModule
from boxagent.domain.memory.contracts import MemoryBackend
from boxagent.domain.memory.evidence import ordered_recall_sources
from boxagent.domain.memory.service import MemoryService
from boxagent.infrastructure.memory.jev_mem.core.graph_db import EventNode
from boxagent.infrastructure.memory.jev_mem.worker import Worker


def test_deep_recall_delivers_scoped_dialogue_support_without_a_reader() -> None:
    def node(key: str, text: str, source: str, session: str) -> EventNode:
        return EventNode(
            node_id=key,
            content_narrative=text,
            timestamp=datetime(2026, 1, 1, tzinfo=UTC),
            attributes={"source": source, "session_id": session, "role": "user"},
        )

    anchor = node("a", "那一趟露营后来怎么样了？", "automatic", "one")
    reply = node("b", "在海边。", "automatic", "one")
    distant = node("c", "新买了一把椅子。", "automatic", "two")
    other = node("d", "露营在森林。", "another-source", "one")
    worker = Worker.__new__(Worker)
    worker.system = Mock()
    worker.system.graph_db.nodes = {n.node_id: n for n in (anchor, reply, distant, other)}
    worker.system.query_engine.query.return_value = (
        SimpleNamespace(anchor_nodes=[anchor], metadata={}),
        anchor.content_narrative,
    )
    worker.direct_query_engine = worker.system.query_engine
    request = {"operation": "query", "question": "露营地点", "top_k": 1}
    raw = worker.handle(request)
    assert [s["id"] for s in raw["supporting_memories"]] == ["b"]
    assert reply.content_narrative in raw["evidence"]
    assert raw["trace"]["supporting_memory_ids"] == ["b"]
    direct = worker.handle({**request, "mode": "direct"})
    assert [row["id"] for row in direct["supporting_memories"]] == ["b"]
    assert reply.content_narrative in direct["evidence"]

    backend = AsyncMock(spec=MemoryBackend)
    backend.query.return_value = raw
    service = MemoryService(backend)
    response = asyncio.run(MemoryModule(service).recall("露营地点"))
    assert response["supporting_memories"][0]["id"] == "b"
    assert service.recalled_memory_ids == {"a", "b"}
    assert "grounding" not in response
    ordered = ordered_recall_sources(
        response["memories"], response["supporting_memories"], raw["trace"]["source_order"]
    )
    assert [item["id"] for item in ordered] == ["a", "b"]

    reply.attributes["source_episode_status"] = "pending"
    interrupted = worker.handle(request)
    assert not interrupted["evidence"] and not interrupted.get("supporting_memories")


def test_source_order_keeps_reply_next_to_question_and_marks_missing_turns() -> None:
    from boxagent.infrastructure.memory.dialogue_support import DialogueTurn, expand_dialogue

    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    turns = [
        DialogueTurn(str(i), "chat", "one", "Sam", stamp, text)
        for i, text in enumerate(["camping?", "At the beach", "OK", "bye", "New topic", "tent"])
    ]
    evidence = expand_dialogue("camping", turns, ["5", "0"], "original")
    assert evidence.source_order == ["0", "1", "4", "5"]
    assert "At the beach\n…\n" in evidence.text
    assert len(evidence.source_order) == len(set(evidence.source_order))
    dated = expand_dialogue("camping", turns, ["0"], "Anchored date", preserve_layout=True)
    assert dated.text.startswith("Anchored date") and "At the beach" in dated.text
    assert not dated.source_order


def test_drilldown_anchors_keep_verbatim_text_and_expand_their_session() -> None:
    from boxagent.infrastructure.memory.dialogue_support import DialogueTurn, expand_dialogue

    long_text = "A cited passage. " + "detail " * 75 + "Verbatim ending."
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    turns = [
        DialogueTurn("anchor", "chat", "first", "Sam", stamp, "Original turn."),
        DialogueTurn("neighbor", "chat", "second", "Jo", stamp, "Adjacent context."),
        DialogueTurn("cited", "chat", "second", "Sam", stamp, long_text),
    ]
    anchors = ["anchor"]
    extra = ["cited", "anchor", "cited", "missing"]
    expanded = expand_dialogue("", turns, anchors, "Original turn.", extra_anchors=extra)
    assert expanded.source_order == ["anchor", "neighbor", "cited"]
    assert long_text in expanded.text
    assert expanded.text.index("Adjacent context.") < expanded.text.index(long_text)
    assert {turn.key for turn in expanded.support} == {"cited", "neighbor"}

    preserved = expand_dialogue(
        "", turns, anchors, "Original turn.", preserve_layout=True, extra_anchors=extra,
    )
    assert preserved.text.startswith("Original turn.\n\nAdditional source passages:")
    assert preserved.text.count("A cited passage.") == preserved.text.count("Original turn.") == 1
    assert not preserved.source_order
    assert [turn.key for turn in preserved.support] == ["cited"]


def test_extra_neighborhood_cannot_spend_the_base_support_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from boxagent.infrastructure.memory import dialogue_support
    from boxagent.infrastructure.memory.dialogue_support import DialogueTurn, expand_dialogue

    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    turns = [
        DialogueTurn(f"{session}:{i}", "chat", str(session), "Sam", stamp, f"Turn {session}:{i}")
        for session in range(17)
        for i in range(6)
    ]
    anchors = [f"{session}:{i}" for session in range(16) for i in (1, 4)]
    lexical_support = [turn for turn in turns if turn.key in {f"{i}:0" for i in range(16)}]
    monkeypatch.setattr(
        dialogue_support, "supporting_turns", Mock(return_value=lexical_support),
    )
    base = expand_dialogue("", turns, anchors, "Raw")
    expanded = expand_dialogue("", turns, anchors, "Raw", extra_anchors=["16:1"])
    assert len(base.support) == 64
    assert set(base.source_order) <= set(expanded.source_order)
    assert expanded.text.startswith(base.text)
    assert set(expanded.source_order) - set(base.source_order) == {"16:0", "16:1", "16:2"}
    direct_only = expand_dialogue(
        "", turns, anchors, "Raw", extra_anchors=["16:1"], extra_neighbors=0,
    )
    assert set(direct_only.source_order) - set(base.source_order) == {"16:1"}


@pytest.mark.parametrize("question", ["Which size?", "您要哪种尺寸？"])
@pytest.mark.parametrize("preserve_layout", [False, True])
def test_exchange_preserves_opposite_speaker_followup_at_budget(
    monkeypatch: pytest.MonkeyPatch, question: str, preserve_layout: bool,
) -> None:
    """An anchored clarification keeps its immediate reply when generic support is full."""
    from datetime import timedelta

    from boxagent.infrastructure.memory import dialogue_support as ds

    start = datetime(2026, 1, 1, tzinfo=UTC)
    turns = [
        ds.DialogueTurn(key, "chat", session, person, start + timedelta(seconds=dt), text)
        for key, session, person, dt, text in (
            ("prior", "A", "user", 0, "Earlier text."),
            ("opener", "A", "assistant", 1, question),
            ("reply", "A", "user", 2, "Size twelve."),
            ("lex", "B", "user", 3, "Another lexical hit."),
        )
    ]
    monkeypatch.setattr(ds, "supporting_turns", Mock(side_effect=([turns[-1]], [turns[-1]])))
    baseline = ds.expand_dialogue(
        question, turns, ["opener"], question, preserve_layout=preserve_layout,
        exchange_turn_ids=set(),
    )
    result = ds.expand_dialogue(
        question, turns, ["opener"], question, preserve_layout=preserve_layout,
        exchange_turn_ids={t.key for t in turns},
    )
    assert {t.key for t in baseline.support} <= {t.key for t in result.support}
    assert "Size twelve." not in baseline.text and result.text.count("Size twelve.") == 1
    assert [t.key for t in result.support].count("reply") == 1
    if not preserve_layout:
        assert [t.key for t in result.support] == ["lex", "reply", "prior"]
        assert result.source_order.index("reply") == result.source_order.index("opener") + 1


def test_exchange_completion_respects_scope_speaker_time_and_immediacy() -> None:
    """A different speaker, same scope, immediate adjacency and a short gap are all required."""
    from datetime import timedelta

    from boxagent.infrastructure.memory.dialogue_support import DialogueTurn, expand_dialogue

    start = datetime(2026, 1, 1, tzinfo=UTC)
    turns = [
        DialogueTurn(key, "chat", session, who, start + timedelta(seconds=t), text)
        for key, session, who, t, text in (
            ("one", "A", "Lee", 0, "Ready?"), ("same", "A", "Lee", 1, "More."),
            ("late", "A", "Sam", 2, "Yes."),
            ("two", "B", "Lee", 0, "Which?"), ("outside", "B", "Sam", 1, "Private."),
            ("three", "C", "Lee", 0, "When?"), ("distant", "C", "Sam", 1801, "Tomorrow."),
        )
    ]
    evidence = expand_dialogue(
        "", turns, ["one", "two", "three"], "Original", preserve_layout=True,
        exchange_turn_ids={t.key for t in turns if t.key != "outside"},
    )
    assert not evidence.support
