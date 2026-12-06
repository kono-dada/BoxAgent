"""Check that a proposed memory answer cites text actually returned by retrieval."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, TypedDict


@dataclass(frozen=True)
class MemoryPassage:
    source_id: str
    text: str


class MemoryCitation(TypedDict):
    source_id: str
    quote: str


class GroundedAnswer(TypedDict):
    status: Literal["supported", "insufficient", "context_only", "unverified"]
    answer: str
    citations: list[MemoryCitation]


class MemoryReader(Protocol):
    async def read(self, question: str, passages: Sequence[MemoryPassage]) -> GroundedAnswer: ...


def unverified() -> GroundedAnswer:
    return {"status": "unverified", "answer": "", "citations": []}


def validate_answer(proposal: object, passages: Sequence[MemoryPassage]) -> GroundedAnswer:
    if not isinstance(proposal, dict):
        return unverified()
    status = proposal.get("status")
    if status == "insufficient":
        return {"status": "insufficient", "answer": "", "citations": []}
    if status == "context_only":
        return {"status": "context_only", "answer": "", "citations": []}
    answer, quotes = proposal.get("answer"), proposal.get("citations")
    if status != "supported" or not isinstance(answer, str) or not answer.strip():
        return unverified()
    if not isinstance(quotes, list) or not quotes:
        return unverified()
    sources = {item.source_id: " ".join(item.text.split()) for item in passages}
    citations: list[MemoryCitation] = []
    for quote in quotes:
        if not isinstance(quote, dict):
            return unverified()
        source, text = quote.get("source_id"), quote.get("quote")
        if not isinstance(source, str) or not isinstance(text, str) or not text.strip():
            return unverified()
        if source not in sources or " ".join(text.split()) not in sources[source]:
            return unverified()
        citations.append({"source_id": source, "quote": text.strip()})
    return {"status": "supported", "answer": answer.strip(), "citations": citations}


def memory_passages(items: Sequence[Mapping[str, object]]) -> list[MemoryPassage]:
    passages = []
    for item in items:
        source = item.get("id")
        content = item.get("content")
        if not isinstance(source, str) or not isinstance(content, str) or not content.strip():
            continue
        metadata = item.get("metadata")
        speaker = metadata.get("speaker") if isinstance(metadata, dict) else None
        fields = [str(v) for v in (item.get("timestamp"), speaker) if v]
        passages.append(MemoryPassage(source, " | ".join([*fields, content])))
    return passages


def recall_passages(evidence: object, items: Sequence[Mapping[str, object]]) -> list[MemoryPassage]:
    """Number excerpts within this retrieval, preserving their text and displayed order."""
    if not isinstance(evidence, str) or not evidence.strip():
        return memory_passages(items)
    blocks = re.split(r"\n(?=\s*\d+\. )", evidence.strip())
    return [
        MemoryPassage(f"excerpt-{i}", text.strip())
        for i, text in enumerate(blocks, 1)
        if text.strip()
    ]


def answer_text(verdict: GroundedAnswer, *, english: bool = False) -> str:
    if verdict["status"] == "supported":
        return verdict["answer"]
    if verdict["status"] == "insufficient":
        return (
            "There is insufficient evidence in memory to confirm that."
            if english
            else "已有记忆里的证据不足，我暂时无法确认。"
        )
    return ""
