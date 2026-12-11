"""Typed System-One decisions; graph nodes and edges remain MAGMA objects."""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import TYPE_CHECKING

from .entity_extraction import normalize_speaker_name, speaker_names_for_node
from .graph_db import EventNode, Link, LinkType, NodeType

if TYPE_CHECKING:
    from numpy.typing import ArrayLike

    from .jev_client import JevClient, ProbabilityResult
    from .jev_mem_config import JevMemConfig
    from .trg_memory import TemporalResonanceGraphMemory


_AGGREGATION_QUERY = re.compile(
    r"\b(?:what|which)\s+(?:other\s+)?"
    r"(?:activities|things|events|places|hobbies|interests|books|movies|bands|"
    r"artists|songs|foods|dishes|sports|projects|trips|jobs|animals|pets|gifts|"
    r"items|skills|classes|friends|countries|cities)\b"
    r"|\b(?:all|list|kinds of|types of|how many)\b"
    r"|\b(?:has|have|did)\s+\S+(?:\s+\S+){0,3}\s+"
    r"(?:done|visited|read|attended|seen|tried|joined|made|played|painted|"
    r"participated|worked|met|traveled|camped|collected)\b"
    r"|哪些|做过什么|去过哪|都有什么|一共|列举|参加过",
    re.IGNORECASE,
)


def is_aggregation_query(question: str) -> bool:
    """Detect enumeration intent using only the question text."""
    return _AGGREGATION_QUERY.search(question) is not None


@dataclass(frozen=True)
class MemoryAdmission:
    should_store: float
    future_utility: float
    importance: float
    novelty: float
    redundancy: float
    recallable_evidence: float = 0.0
    factual_evidence: float = 0.0
    current_only: float = 0.0
    one_off_request: float = 0.0

    def score(self, weights: tuple[float, float, float, float]) -> float:
        # A reliable duplicate or current-turn classification blocks an automatic write.
        if self.redundancy >= 0.80 or self.current_only >= 0.75:
            return 0.0
        if self.one_off_request >= 0.75 and self.factual_evidence < 0.80:
            return 0.0
        a, b, c, d = weights
        utility = (a * self.future_utility + b * self.importance + c * self.novelty) / (a + b + c)
        weighted = self.should_store * max(0.0, utility - d * self.redundancy)
        return max(weighted, self.recallable_evidence)


@dataclass(frozen=True)
class MemoryTypeScores:
    episodic: float
    semantic: float
    procedural: float
    preference: float


@dataclass(frozen=True)
class GraphNeeds:
    semantic: float
    temporal: float
    causal: float
    entity: float
    multi_hop_need: float
    recency_importance: float


def timestamp_value(timestamp: datetime | None) -> float | None:
    """Normalize legacy naive dates as UTC for consistent ordering."""
    if timestamp is None:
        return None
    return timestamp.replace(tzinfo=timestamp.tzinfo or timezone.utc).timestamp()


def node_state(node, *, include_temporal=False):
    content = (getattr(node, "content_narrative", "")
               or getattr(node, "summary", "")
               or getattr(node, "title", ""))
    timestamp = (getattr(node, "timestamp", None)
                 or getattr(node, "start_timestamp", None))
    state = {"id": node.node_id, "content": content,
            "timestamp": timestamp.isoformat() if timestamp else None,
            "entities": node.attributes.get("entities", [])}
    if include_temporal:
        from .temporal_parser import TemporalParser
        state.update(timestamp_role="observation_time; not necessarily the event date",
                     temporal_references=TemporalParser().describe_references(
                         content, timestamp))
    return state


def is_retrievable_node(node):
    """Raw observations and their derived episode/narrative projections are evidence."""
    return getattr(node, "node_type", None) in {
        NodeType.EVENT, NodeType.EPISODE, NodeType.NARRATIVE,
    }


def cosine(left: "ArrayLike | None", right: "ArrayLike | None") -> float:
    if left is None or right is None:
        return 0.0
    import numpy as np

    a, b = np.asarray(left).reshape(-1), np.asarray(right).reshape(-1)
    norm = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.clip(np.dot(a, b) / norm, 0, 1)) if norm else 0.0


def _entity_strings(node: EventNode) -> set[str]:
    values = node.attributes.get("entities", [])
    if not isinstance(values, (list, tuple, set)):
        return set()
    return {value for value in values if isinstance(value, str) and value.strip()}


def _shares_entity(
    entities: set[str], speakers: set[str], other: EventNode, *, speaker_aware: bool,
) -> bool:
    exact = entities & _entity_strings(other)
    if not exact or not speaker_aware:
        return bool(exact)
    excluded = speakers | speaker_names_for_node(other.attributes, other.content_narrative)
    return any(normalize_speaker_name(entity) not in excluded for entity in exact)


def find_candidates(
    trg: "TemporalResonanceGraphMemory", node: EventNode, top_k: int, *,
    speaker_aware_entity_gating: bool = True,
) -> list[EventNode]:
    """Bound the Jev candidate set using vector, keyword, entity and time signals."""
    vector_scores: dict[str, float] = {}
    if node.embedding_vector is not None:
        import numpy as np

        for node_id, _, _ in trg.vector_db.search(np.asarray(node.embedding_vector), k=top_k):
            candidate = trg.graph_db.get_node(node_id)
            if candidate is not None:
                vector_scores[node_id] = 2.0 * cosine(node.embedding_vector, candidate.embedding_vector)
    entities = _entity_strings(node)
    speakers = (
        speaker_names_for_node(node.attributes, node.content_narrative)
        if speaker_aware_entity_gating else set()
    )
    keywords = set(trg.keyword_enricher.extract_keywords(node.content_narrative))
    moment = timestamp_value(node.timestamp)
    scored: list[tuple[float, EventNode]] = []
    for candidate in trg.graph_db.nodes.values():
        if (not isinstance(candidate, EventNode) or candidate.node_type != NodeType.EVENT
                or candidate.node_id == node.node_id):
            continue
        score = vector_scores.get(candidate.node_id, 0.0)
        if _shares_entity(entities, speakers, candidate, speaker_aware=speaker_aware_entity_gating):
            score += 2.0
        other_words = set(candidate.attributes.get("keywords", []))
        score += len(keywords & other_words) / max(1, len(keywords))
        other_time = timestamp_value(candidate.timestamp)
        if moment is not None and other_time is not None:
            score += 0.25 / (1 + abs(moment - other_time) / 86400)
        scored.append((score, candidate))
    scored.sort(key=lambda entry: (-entry[0], entry[1].node_id))
    return [candidate for _, candidate in scored[:top_k]]


_ASSISTANT_ACK = re.compile(
    r"(?:好的?|收到|没问题|了解|明白|谢谢|嗯+|知道了|ok(?:ay)?|got it|sure|understood|thanks)"
    r"(?:[\s，,。.!！]*(?:啊|呀|了|的|好的|收到|谢谢|thanks))*[\s。.!！]*",
    re.IGNORECASE,
)
_ASSISTANT_UNCERTAIN = re.compile(
    r"(?:我(?:也|还|暂时)?(?:不确定|无法确认|不能确认|猜|没法确认|无法帮|不能帮)|"
    r"无法确认|不能确定|暂时找不到|暂时无法|未经验证|(?:很有)?可能(?:是|会|已经)|大概(?:是|在|有)|"
    r"^(?:抱歉[，,：: ]*)?(?:可能|大概|也许)|(?:执行|请求|连接)(?:失败|超时)|"
    r"请稍后(?:再试|重试)|i(?:'m| am) not sure|i (?:guess|cannot confirm|can't confirm|cannot help|can't help)|"
    r"^(?:probably|possibly|maybe)\b|unable to (?:verify|confirm)|please try again)",
    re.IGNORECASE,
)


def assistant_local_rejection(reply: str, user_text: str) -> str:
    clean = unicodedata.normalize("NFKC", reply).strip()
    if _ASSISTANT_ACK.fullmatch(clean):
        return "assistant_chitchat"
    if _ASSISTANT_UNCERTAIN.search(clean):
        return "assistant_uncertain"
    content = re.sub(r"[^\w]", "", clean.casefold())
    normalized_user = unicodedata.normalize("NFKC", user_text)
    user = re.sub(r"[^\w]", "", normalized_user.casefold())
    if not content:
        return "assistant_low_value"
    if content == user or (
        min(len(content), len(user)) >= 12
        and re.findall(r"\d+", clean) == re.findall(r"\d+", normalized_user)
        and abs(len(content) - len(user)) <= max(len(content), len(user)) * 0.10
        and SequenceMatcher(None, content, user).ratio() >= 0.94
    ):
        return "assistant_redundant"
    if len(content) < 4:
        return "assistant_low_value"
    return ""


@dataclass(frozen=True)
class AssistantAdmission:
    grounded: float
    future_utility: float
    substantive: float
    chitchat: float
    uncertain: float
    redundancy: float

    @property
    def score(self) -> float:
        return min(self.grounded, self.future_utility, self.substantive)

    @property
    def reason(self) -> str:
        for score, reason in (
            (self.chitchat, "assistant_chitchat"),
            (self.uncertain, "assistant_uncertain"),
            (self.redundancy, "assistant_redundant"),
        ):
            if score >= 0.50:
                return reason
        return "assistant_admitted" if self.score >= 0.75 else "assistant_gate_rejected"


class WritePolicy:
    def __init__(self, client: "JevClient", config: "JevMemConfig") -> None:
        self.client = client
        self.config = config

    def memory_type(self, content: str) -> MemoryTypeScores | None:
        """Classify an observation without asking whether it should be stored."""
        from .jev_questions import memory_type_questions
        result: ProbabilityResult | None = self.client.evaluate(
            "memory_type", {"observation": content}, memory_type_questions(),
            mock_values=dict(episodic=0.8, semantic=0.7, procedural=0.1,
                preference=0.9 if any(w in content.lower() for w in (
                    "prefer", "like", "favorite", "喜欢", "偏好", "不吃", "不要")) else 0.1))
        return MemoryTypeScores(**result.values) if result is not None else None

    def assess_assistant(self, content: str, user_text: str) -> AssistantAdmission | None:
        from .jev_questions import assistant_observation_questions

        result = self.client.evaluate(
            "assistant_observation", {"observation": content, "user_text": user_text},
            assistant_observation_questions(),
            mock_values={"grounded": 0.9, "future_utility": 0.9, "substantive": 0.9,
                         "chitchat": 0.0, "uncertain": 0.0, "redundancy": 0.0},
        )
        if result is None:
            return None
        return AssistantAdmission(**{
            key: result.values[key] for key in AssistantAdmission.__dataclass_fields__
        })

    def assess_observation(
        self, content: str, duplicate: bool = False,
        recent_memories: list[dict[str, object]] | None = None,
    ) -> tuple[MemoryAdmission, MemoryTypeScores] | None:
        """One shared-state request for admission and independent type scores."""
        from .jev_questions import choice_fixture, observation_questions
        questions = observation_questions()
        # Upstream's whitespace-only heuristic rejects ordinary Chinese text,
        # where a full preference sentence often contains no spaces.  The
        # deterministic fixture is explicit mock-mode behavior; live Jev
        # still decides from the typed questions above.
        normalized = content.strip()
        contains_cjk = any("\u4e00" <= character <= "\u9fff"
                           for character in normalized)
        meaningful = (len(content.split()) >= 4
                      or (contains_cjk and len(normalized) >= 6)
                      or len(normalized) >= 12)
        mock = dict(should_store=0.95 if meaningful else 0.05, future_utility=0.9,
                    importance=0.8, novelty=0.0 if duplicate else 0.9, redundancy=float(duplicate),
                    eligibility=choice_fixture(questions["eligibility"], "discard"),
                    personal_fact=0.0, standing_preference=0.0, event_or_plan=0.0,
                    current_only=float(not meaningful), one_off_request=0.0, fiction_or_quote_only=0.0,
                    episodic=0.8, semantic=0.7, procedural=0.1,
                    preference=0.9 if any(w in content.lower() for w in (
                        "prefer", "like", "favorite", "喜欢", "偏好", "不吃", "不要")) else 0.1)
        result = self.client.evaluate("observation", {"observation": content, "exact_duplicate": duplicate,
                                     "recent_memories": recent_memories or []}, questions, mock_values=mock)
        if result is None:
            return None
        values = result.values
        eligibility = result.choices["eligibility"].probabilities["remember"]
        factual_evidence = max(values["personal_fact"], values["event_or_plan"])
        # Strong direct evidence can suffice. Otherwise look for agreement between
        # the broad decision and a specific reason the turn is useful later.
        direct_evidence = max(eligibility, factual_evidence)
        corroborated_evidence = min(
            max(eligibility, values["should_store"]),
            max(factual_evidence, values["standing_preference"], values["future_utility"]),
        )
        strong_evidence = direct_evidence if direct_evidence >= 0.80 else 0.0
        admission = MemoryAdmission(
            should_store=values["should_store"], future_utility=values["future_utility"],
            importance=values["importance"], novelty=values["novelty"], redundancy=values["redundancy"],
            recallable_evidence=max(strong_evidence, corroborated_evidence),
            factual_evidence=factual_evidence,
            current_only=max(values["current_only"], values["fiction_or_quote_only"]),
            one_off_request=values["one_off_request"],
        )
        memory_type = MemoryTypeScores(**{key: result.values[key] for key in MemoryTypeScores.__dataclass_fields__})
        return admission, memory_type

    def relations(self, node: EventNode, candidates: Sequence[EventNode]) -> list[Link] | None:
        if not candidates:
            return []
        from .jev_questions import relation_questions

        speaker_aware = self.config.speaker_aware_entity_gating
        entities = _entity_strings(node)
        speakers = (
            speaker_names_for_node(node.attributes, node.content_narrative)
            if speaker_aware else set()
        )
        exact_matches = [
            _shares_entity(entities, speakers, other, speaker_aware=speaker_aware)
            for other in candidates
        ]
        questions, mock = {}, {}
        for i, (other, exact) in enumerate(zip(candidates, exact_matches, strict=True)):
            prefix = f"pair_{i}_"
            for name, question in relation_questions(i, infer_identity=not exact).items():
                key = prefix + name
                questions[key] = question
                mock[key] = cosine(node.embedding_vector, other.embedding_vector) if name == "semantic" else 0.0
        result: ProbabilityResult | None = self.client.evaluate(
            "relations", {"new_memory": node_state(node), "candidates": [node_state(n) for n in candidates]},
            questions, mock_values=mock,
        )
        if result is None:
            return None

        links: list[Link] = []
        entity_links: list[tuple[bool, float, Link]] = []
        cap = self.config.max_entity_links_per_node
        session_id = node.attributes.get("session_id")

        def add(
            source: str, target: str, kind: LinkType, subtype: str, probability: float,
            origin: str, *, cross_session: bool = False,
        ) -> None:
            if not (probability >= self.config.relation_threshold):
                return
            link = Link(
                source_node_id=source, target_node_id=target, link_type=kind,
                properties={"sub_type": subtype, "confidence": probability, "probability": probability},
                metadata={"controller": "jev-mem", "origin": origin},
            )
            if cap and kind == LinkType.ENTITY:
                entity_links.append((cross_session, probability, link))
            else:
                links.append(link)

        for i, (other, exact) in enumerate(zip(candidates, exact_matches, strict=True)):
            prefix = f"pair_{i}_"
            source, target = node.node_id, other.node_id
            values = result.values
            add(source, target, LinkType.SEMANTIC, "RELATED_TO", values[prefix + "semantic"], result.source)
            add(source, target, LinkType.CAUSAL, "LEADS_TO", values[prefix + "causes"], result.source)
            add(target, source, LinkType.CAUSAL, "LEADS_TO", values[prefix + "caused_by"], result.source)
            other_session = other.attributes.get("session_id")
            add(
                source, target, LinkType.ENTITY, "SHARED_ENTITY",
                1.0 if exact else values[prefix + "entity"],
                "exact_identifier" if exact else result.source,
                cross_session=(
                    session_id is not None and other_session is not None and session_id != other_session
                ),
            )

        entity_links.sort(key=lambda item: (not item[0], -item[1]))
        links.extend(link for _, _, link in entity_links[:cap])
        return links


def allocate_graph_budgets(needs, config):
    """Largest-remainder integer allocation; the total never exceeds B."""
    graphs = ("semantic", "temporal", "causal", "entity")
    budgets = dict.fromkeys(graphs, 0)
    active = [g for g in graphs if getattr(needs, g) > 0 and getattr(needs, g) >= config.graph_activation_threshold]
    if not active or not config.total_graph_budget:
        return budgets
    active.sort(key=lambda g: (-getattr(needs, g), g))
    minimum = config.minimum_graph_budget
    if minimum:
        # A small budget can activate only the highest-need graphs.
        active = active[:max(1, config.total_graph_budget // minimum)]
        minimum = min(minimum, config.total_graph_budget)
    for g in active:
        budgets[g] = minimum
    remaining = config.total_graph_budget - sum(budgets.values())
    largest = max(getattr(needs, g) for g in active)
    weights = {g: (getattr(needs, g) / largest) ** config.probability_exponent for g in active}
    total = sum(weights.values())
    shares = {g: remaining * weights[g] / total for g in active}
    for g in active:
        budgets[g] += int(shares[g])
    for g in sorted(active, key=lambda g: (-(shares[g] % 1), g))[:config.total_graph_budget - sum(budgets.values())]:
        budgets[g] += 1
    return budgets
