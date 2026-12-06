"""Choose distinct graph neighbors before charging relation or network budgets."""

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from .graph_db import EpisodeNode, EventNode, Link, LinkStatus, SessionNode
from .jev_mem_policies import GraphNeeds, is_retrievable_node


type GraphNode = EventNode | EpisodeNode | SessionNode


@dataclass(frozen=True)
class Candidate:
    node: GraphNode
    link: Link
    parent: str
    relation: str
    strength: float
    priority: float


def select_neighbors(
    parents: Sequence[GraphNode],
    visited: set[str],
    quotas: Mapping[str, int],
    needs: GraphNeeds,
    get_neighbors: Callable[[str], Iterable[tuple[GraphNode, Link]]],
    similarity: Callable[[GraphNode], float],
    remaining: Callable[[], float],
    edge_limit: int,
    count: int,
    *,
    balance_relations: bool = False,
    entity_degree: Callable[[str], int] | None = None,
) -> tuple[list[Candidate], int]:
    """Rank all eligible encounters within the scan budget; spend once per selected node."""
    candidates: dict[tuple[str, str], Candidate] = {}
    scanned = 0
    for parent in parents:
        if scanned >= edge_limit or remaining() <= 0:
            break
        for node, link in get_neighbors(parent.node_id):
            if scanned >= edge_limit or remaining() <= 0:
                break
            scanned += 1
            relation = link.link_type.value.lower()
            if (
                node.node_id in visited
                or quotas.get(relation, 0) <= 0
                or not is_retrievable_node(node)
                or node.attributes.get("source_episode_status") == "pending"
                or link.metadata.get("status") not in (None, "ACTIVE", LinkStatus.ACTIVE)
            ):
                continue
            strength = float(
                link.properties.get("probability", link.properties.get("confidence", 0.5))
            )
            strength = min(1.0, max(0.0, strength))
            if relation == "entity" and entity_degree is not None:
                strength /= math.log2(2.0 + max(1, entity_degree(node.node_id)))
            priority = 0.75 * similarity(node) + 0.25 * strength * getattr(needs, relation)
            key = node.node_id, relation if balance_relations else ""
            old = candidates.get(key)
            if old is None or priority > old.priority:
                candidates[key] = Candidate(
                    node, link, parent.node_id, relation, strength, priority
                )
    if balance_relations:
        return _balanced(candidates.values(), quotas, count, remaining), scanned
    selected = []
    left = dict(quotas)
    for candidate in sorted(candidates.values(), key=lambda c: (-c.priority, c.node.node_id)):
        if len(selected) >= count or remaining() <= 0:
            break
        if left[candidate.relation] > 0:
            selected.append(candidate)
            left[candidate.relation] -= 1
    return selected, scanned


def _balanced(
    candidates: Iterable[Candidate],
    quotas: Mapping[str, int],
    count: int,
    remaining: Callable[[], float],
) -> list[Candidate]:
    """Share a small scoring batch using the router's relative graph budgets."""
    groups: dict[str, list[Candidate]] = {key: [] for key in quotas}
    for candidate in candidates:
        groups[candidate.relation].append(candidate)
    for group in groups.values():
        group.sort(key=lambda c: (c.priority, c.node.node_id))
    spent = dict.fromkeys(quotas, 0)
    selected: dict[str, Candidate] = {}
    while len(selected) < count and remaining() > 0:
        available = [g for g, items in groups.items() if items and spent[g] < quotas[g]]
        if not available:
            break
        # Weighted fair allocation; empty queues and duplicates do not burn seats.
        graph = min(
            available, key=lambda g: ((spent[g] + 1) / quotas[g], -groups[g][-1].priority, g)
        )
        item = groups[graph].pop()
        if item.node.node_id not in selected:
            selected[item.node.node_id] = item
            spent[graph] += 1
    return list(selected.values())
