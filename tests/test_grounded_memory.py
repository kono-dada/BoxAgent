import asyncio
from collections.abc import Sequence
from unittest.mock import AsyncMock

from boxagent.application.memory import MemoryModule
from boxagent.domain.memory.contracts import MemoryBackend
from boxagent.domain.memory.grounding import (
    GroundedAnswer,
    MemoryPassage,
    recall_passages,
    validate_answer,
)
from boxagent.domain.memory.service import MemoryService


def test_quote_must_belong_to_the_cited_passage() -> None:
    passages = [MemoryPassage("a", "Sam: I had tea."), MemoryPassage("b", "Pat: I had coffee.")]
    proposal = {
        "status": "supported",
        "answer": "Tea",
        "citations": [{"source_id": "a", "quote": "I had tea."}],
    }
    assert validate_answer(proposal, passages)["status"] == "supported"
    for citation in (
        {"source_id": "b", "quote": "I had tea."},
        {"source_id": "missing", "quote": "I had tea."},
        {"source_id": "a", "quote": ""},
    ):
        assert (
            validate_answer({**proposal, "citations": [citation]}, passages)["status"]
            == "unverified"
        )
    assert validate_answer({**proposal, "citations": []}, passages)["status"] == "unverified"
    parts = recall_passages("1. Sam: tea\n\n2. Pat: coffee", [])
    assert [p.text for p in parts] == ["1. Sam: tea", "2. Pat: coffee"]


class Reader:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    async def read(self, question: str, passages: Sequence[MemoryPassage]) -> GroundedAnswer:
        self.calls += 1
        assert question and passages
        if self.fail:
            raise TimeoutError
        return {"status": "insufficient", "answer": "", "citations": []}


def test_harness_and_explicit_recall_keep_lookup_ids_separate_from_historical_claims() -> None:
    async def exercise() -> None:
        backend = AsyncMock(spec=MemoryBackend)
        backend.query.return_value = {
            "memories": [{"id": "m", "content": "I had tea.", "metadata": {"speaker": "Pat"}}],
            "evidence": "Pat said: I had tea.",
            "trace": {},
        }
        reader = Reader()
        module = MemoryModule(MemoryService(backend), reader=reader)
        recall = await module.recall("What did Sam drink?")
        assert recall["grounding"]["status"] == "insufficient"
        assert recall["memories"][0]["id"] == "m"
        bundle = await module.evidence_with_trace("What did Sam drink?")
        assert bundle["items"] == [{"kind": "memory_answer", **recall["grounding"]}]
        assert bundle["retrieval"]["evidence"][0]["id"] == "m"
        packet = await module.context_packet("What did Sam drink?")
        assert '"speaker":"Pat"' in packet
        assert reader.calls == 2
        reader.fail = True
        assert (await module.recall("What did Sam drink?"))["grounding"]["status"] == "unverified"

    asyncio.run(exercise())
