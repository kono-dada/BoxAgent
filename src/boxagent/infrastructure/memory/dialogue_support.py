"""Find complementary published turns for a deep recall, within the anchor sources."""

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise

_WORD = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+", re.IGNORECASE)
_QUESTION_END = re.compile(r"""？|\?(?=$|[\s"'’”)\]])""")
_EXCHANGE_RESERVE = 2
_STOP = frozenset(
    [
        "the",
        "an",
        "to",
        "is",
        "did",
        "was",
        "does",
        "what",
        "has",
        "how",
        "which",
        "who",
        "would",
        "be",
        "could",
        "and",
        "of",
        "for",
        "with",
        "their",
        "where",
        "when",
        "from",
        "her",
        "his",
        "have",
        "that",
        "she",
        "he",
        "they",
        "about",
        "in",
        "or",
        "a",
        "on",
    ]
)


def _terms(text: str) -> set[str]:
    terms: set[str] = set()
    for word in _WORD.findall(text.lower()):
        if word in _STOP:
            continue
        if "\u3400" <= word[0] <= "\u9fff":
            terms.update(word[i : i + 2] for i in range(max(1, len(word) - 1)))
        else:
            # Compare word prefixes so paintings, painting and painted can match.
            terms.add(word[:5])
    return terms


@dataclass(frozen=True)
class DialogueTurn:
    key: str
    source: str
    session: str
    speaker: str
    timestamp: datetime
    text: str


def dialogue_turn(
    key: str, kind: str, attributes: Mapping[str, object], timestamp: datetime | None, content: str
) -> DialogueTurn | None:
    source, session = attributes.get("source"), attributes.get("session_id")
    if (
        kind != "EVENT"
        or attributes.get("source_episode_status") == "pending"
        or not isinstance(source, str)
        or not source
        or not isinstance(session, (int, str))
        or session == ""
        or timestamp is None
    ):
        return None
    speaker = attributes.get("speaker") or attributes.get("role") or ""
    text = attributes.get("original_text") or content
    if not isinstance(text, str) or not text.strip():
        return None
    return DialogueTurn(key, source, str(session), str(speaker), timestamp, text)


def supporting_turns(
    question: str, turns: Iterable[DialogueTurn], anchors: Sequence[str], *, limit: int = 16
) -> list[DialogueTurn]:
    """Add missing turns by topical overlap and proximity to already retrieved turns."""
    by_id = {turn.key: turn for turn in turns}
    sources = {by_id[key].source for key in anchors if key in by_id}
    query = _terms(question)
    if not sources or not query:
        return []
    ranks = {key: i for i, key in enumerate(anchors)}
    sessions: dict[tuple[str, str], list[DialogueTurn]] = defaultdict(list)
    matches: dict[str, set[str]] = {}
    frequency: Counter[str] = Counter()
    for turn in by_id.values():
        if turn.source not in sources:
            continue
        sessions[turn.source, turn.session].append(turn)
        overlap = query & _terms(turn.text)
        matches[turn.key] = overlap
        frequency.update(overlap)
    weights = {
        term: math.log((1 + len(matches)) / (1 + count)) for term, count in frequency.items()
    }
    scores = []
    for session in sessions.values():
        # Stable order preserves ingestion order when several turns share a timestamp.
        session.sort(key=lambda t: t.timestamp.timestamp())
        for index, turn in enumerate(session):
            if turn.key in ranks:
                continue
            own = sum(weights[t] for t in sorted(matches[turn.key]))
            nearby = 0.0
            for neighbor in session[max(0, index - 1) : index + 2]:
                if (
                    neighbor == turn
                    or abs(neighbor.timestamp.timestamp() - turn.timestamp.timestamp()) > 1800
                ):
                    continue
                adjacent = sum(weights[t] for t in sorted(matches[neighbor.key]))
                bonus = 2 / (1 + ranks[neighbor.key] / 8) if neighbor.key in ranks else 0.0
                nearby = max(nearby, 0.65 * adjacent + bonus)
            if own or nearby:
                scores.append((own + nearby, turn))
    scores.sort(key=lambda pair: -pair[0])
    return [turn for _, turn in scores[: min(len(ranks), limit)]]


def render_support(turns: Sequence[DialogueTurn]) -> str:
    if not turns:
        return ""
    return "\n\nAdditional source passages:\n" + "\n".join(
        f"[{turn.timestamp.date()}] [{turn.speaker or 'unknown'}] {turn.text[:480]}"
        for turn in turns
    )


@dataclass(frozen=True)
class DialogueEvidence:
    text: str
    support: list[DialogueTurn]
    source_order: list[str]


def _exchange_replies(
    turns: Sequence[DialogueTurn],
    initiators: Sequence[str],
    covered: set[str],
    eligible: AbstractSet[str] | None,
) -> list[DialogueTurn]:
    """Reserve at most two immediate replies, including replies to lexical support questions."""
    if not initiators or (eligible is not None and not eligible):
        return []
    ranks = {key: i for i, key in enumerate(dict.fromkeys(initiators))}
    sessions: dict[tuple[str, str], list[DialogueTurn]] = defaultdict(list)
    for turn in turns:
        sessions[turn.source, turn.session].append(turn)
    candidates: list[tuple[bool, int, DialogueTurn]] = []
    for group in sessions.values():
        group.sort(key=lambda turn: turn.timestamp.timestamp())
        for opener, reply in pairwise(group):
            if opener.key not in ranks or reply.key in covered:
                continue
            if eligible is not None and (opener.key not in eligible or reply.key not in eligible):
                continue
            speaker = opener.speaker.strip().casefold()
            respondent = reply.speaker.strip().casefold()
            if not speaker or not respondent or speaker == respondent:
                continue
            if not _QUESTION_END.search(opener.text):
                continue
            if reply.timestamp.timestamp() - opener.timestamp.timestamp() > 1800:
                continue
            # A user's response to a clarification supplies first-hand evidence.
            candidates.append((respondent != "user", ranks[opener.key], reply))
    candidates.sort(key=lambda item: (item[0], item[1]))
    return [reply for _, _, reply in candidates[:_EXCHANGE_RESERVE]]


def _expand_base_dialogue(
    question: str,
    turns: Sequence[DialogueTurn],
    anchors: Sequence[str],
    original: str,
    *,
    preserve_layout: bool = False,
    exchange_turn_ids: AbstractSet[str] | None = None,
) -> DialogueEvidence:
    """Reassemble nearby turns in source order, preserving non-dialogue and temporal evidence."""
    support = supporting_turns(question, turns, anchors)
    by_id = {t.key: t for t in turns}
    anchor_ids = set(anchors)
    initiators = [*anchors, *(turn.key for turn in support)]
    if preserve_layout or not support or not anchor_ids <= by_id.keys():
        replies = _exchange_replies(turns, initiators, set(initiators), exchange_turn_ids)
        support = [*support, *replies]
        return DialogueEvidence(original + render_support(support), support, [])
    sessions: dict[tuple[str, str], list[DialogueTurn]] = {}
    for key in anchors:
        anchor = by_id[key]
        sessions.setdefault((anchor.source, anchor.session), [])
    for turn in turns:
        group = sessions.get((turn.source, turn.session))
        if group is not None:
            group.append(turn)
    positions: dict[str, tuple[list[DialogueTurn], int]] = {}
    for group in sessions.values():
        group.sort(key=lambda t: t.timestamp.timestamp())
        for i, turn in enumerate(group):
            positions[turn.key] = group, i
    selected = anchor_ids | {t.key for t in support}
    topical_count = len(support)
    budget = min(48, len(anchors) * 2)
    expansion_order = anchors
    if len(sessions) > 10:
        budget = min(64, len(anchors) * 2)
        session_counts = Counter((by_id[key].source, by_id[key].session) for key in selected)
        expansion_order = sorted(
            anchors, key=lambda key: session_counts[by_id[key].source, by_id[key].session] != 1
        )
    for key in expansion_order:
        group, i = positions[key]
        for candidate in group[max(0, i - 1) : i + 2]:
            if (
                candidate.key not in selected
                and len(support) < budget
                and abs(candidate.timestamp.timestamp() - by_id[key].timestamp.timestamp()) <= 1800
            ):
                support.append(candidate)
                selected.add(candidate.key)
    # Keep the original base intact at saturation. Two reserved adjacency slots
    # go to actual exchanges before any optional drill-down neighborhood.
    replies = _exchange_replies(turns, initiators, selected, exchange_turn_ids)
    support[topical_count:topical_count] = replies
    selected.update(turn.key for turn in replies)
    # A lexical hit can come from a session with no original anchor.
    for hit in support:
        if (hit.source, hit.session) not in sessions:
            sessions[hit.source, hit.session] = sorted(
                (t for t in turns if (t.source, t.session) == (hit.source, hit.session)),
                key=lambda t: t.timestamp.timestamp(),
            )
    excerpts = []
    source_order = []
    for group in sessions.values():
        lines: list[str] = []
        previous = -2
        for i, turn in enumerate(group):
            if turn.key not in selected:
                continue
            if lines and i != previous + 1:
                lines.append("…")
            text = turn.text if turn.key in anchor_ids else turn.text[:480]
            lines.append(f"[{turn.timestamp.date()}] [{turn.speaker or 'unknown'}] {text}")
            source_order.append(turn.key)
            previous = i
        excerpts.append("\n".join(lines))
    return DialogueEvidence("\n\n".join(excerpts), support, source_order)


def extend_dialogue(
    base: DialogueEvidence,
    turns: Sequence[DialogueTurn],
    anchors: Sequence[str],
    extra_anchors: Sequence[str],
    *,
    preserve_layout: bool = False,
    extra_neighbors: int = 1,
    extra_turn_ids: AbstractSet[str] | None = None,
) -> DialogueEvidence:
    """Reserve all base passages before adding a separate, scoped neighborhood."""
    base_ids = {*anchors, *(turn.key for turn in base.support)}
    by_id = {
        turn.key: turn for turn in turns
        if extra_turn_ids is None or turn.key in extra_turn_ids
    }
    requested = [
        key for key in dict.fromkeys(extra_anchors) if key in by_id and key not in base_ids
    ]
    if not requested:
        return base
    selected = set(requested)
    if extra_neighbors > 0 and not preserve_layout:
        sessions: dict[tuple[str, str], list[DialogueTurn]] = defaultdict(list)
        for turn in turns:
            sessions[turn.source, turn.session].append(turn)
        for session in sessions.values():
            session.sort(key=lambda turn: turn.timestamp.timestamp())
            for index, turn in enumerate(session):
                if turn.key not in requested:
                    continue
                for neighbor in session[
                    max(0, index - extra_neighbors) : index + extra_neighbors + 1
                ]:
                    if (
                        neighbor.key in by_id and neighbor.key not in base_ids
                        and abs(neighbor.timestamp.timestamp() - turn.timestamp.timestamp()) <= 1800
                    ):
                        selected.add(neighbor.key)
    rank = {key: order for order, key in enumerate(requested)}
    session_rank = {
        (by_id[key].source, by_id[key].session): rank[key] for key in reversed(requested)
    }
    added = sorted(
        (turn for key, turn in by_id.items() if key in selected),
        key=lambda turn: (session_rank[turn.source, turn.session], turn.timestamp.timestamp()),
    )
    if preserve_layout:
        return DialogueEvidence(base.text + render_support(added), [*base.support, *added], [])
    extra_text = "\n\nAdditional source passages:\n" + "\n".join(
        f"[{turn.timestamp.date()}] [{turn.speaker or 'unknown'}] "
        f"{turn.text if turn.key in rank else turn.text[:480]}"
        for turn in added
    )
    order = base.source_order or list(dict.fromkeys((*anchors, *(t.key for t in base.support))))
    return DialogueEvidence(
        base.text + extra_text, [*base.support, *added], [*order, *(turn.key for turn in added)]
    )


def expand_dialogue(
    question: str,
    turns: Sequence[DialogueTurn],
    anchors: Sequence[str],
    original: str,
    *,
    preserve_layout: bool = False,
    extra_anchors: Sequence[str] = (),
    extra_neighbors: int = 1,
    exchange_turn_ids: AbstractSet[str] | None = None,
) -> DialogueEvidence:
    """Pack the stable base, priority exchange partners and optional cited sources."""
    base = _expand_base_dialogue(
        question, turns, anchors, original, preserve_layout=preserve_layout,
        exchange_turn_ids=exchange_turn_ids,
    )
    if not extra_anchors:
        return base
    return extend_dialogue(
        base, turns, anchors, extra_anchors,
        preserve_layout=preserve_layout, extra_neighbors=extra_neighbors,
    )
