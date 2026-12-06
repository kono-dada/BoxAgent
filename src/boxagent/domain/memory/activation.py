"""Typed retrieval activation payloads for live memory visualization."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from typing import NotRequired, TypedDict

from boxagent.core.ids import new_memory_activation_id
from boxagent.domain.memory.evidence import PublicMemoryItem


class ActivationNode(TypedDict):
    id: str
    type: str
    content: str
    timestamp: str | None
    source: str | None
    dia_id: str | None
    speaker: str | None
    hop: int | None
    score: float | None
    graph_rank: int | None
    is_seed: bool
    in_graph_top_k: bool
    in_support: bool
    in_context: bool
    path: list[str]
    metadata: NotRequired[dict[str, object]]


class ActivationEdge(TypedDict):
    id: str
    source: str
    target: str
    relation: str
    hop: int
    score: float | None


class MemoryActivation(TypedDict):
    activation_id: str
    occurred_at: float
    query: str
    mode: str
    consumer: str
    status: str
    depth: int
    stopping_decision: str
    latency_ms: float
    support_ms: float
    top_k: int
    graph_node_count: int
    graph_edge_count: int
    seed_ids: list[str]
    visited_ids: list[str]
    graph_selected_ids: list[str]
    support_ids: list[str]
    context_ids: list[str]
    nodes: list[ActivationNode]
    edges: list[ActivationEdge]


type ActivationListener = Callable[[MemoryActivation], None]


def _as_str_list(value: object) -> list[str]:
    if not isinstance(value, list | tuple):
        return []
    seen: set[str] = set()
    items: list[str] = []
    for item in value:
        if isinstance(item, str) and item and item not in seen:
            seen.add(item)
            items.append(item)
    return items


def _as_optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, int | float):
        return float(value)
    return default


def _as_optional_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    return None


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int | float):
        return int(value)
    return default


def _node_record_from_public(item: PublicMemoryItem) -> dict[str, object]:
    metadata = dict(item.get("metadata") or {})
    timestamp = item.get("timestamp")
    return {
        "id": item["id"] or "",
        "type": str(item.get("type") or "EVENT"),
        "content": str(item.get("content") or ""),
        "timestamp": timestamp if isinstance(timestamp, str) else None,
        "source": _as_optional_str(metadata.get("source")),
        "dia_id": _as_optional_str(metadata.get("dia_id")),
        "speaker": _as_optional_str(metadata.get("speaker")),
        "metadata": metadata,
    }


def _collect_node_records(
    raw: Mapping[str, object] | None,
    memories: Sequence[PublicMemoryItem],
    supporting_memories: Sequence[PublicMemoryItem],
) -> dict[str, dict[str, object]]:
    records: dict[str, dict[str, object]] = {}
    for item in (*memories, *supporting_memories):
        node_id = item.get("id")
        if isinstance(node_id, str) and node_id:
            records[node_id] = _node_record_from_public(item)
    if raw is not None:
        raw_nodes = raw.get("nodes")
        if isinstance(raw_nodes, Sequence) and not isinstance(raw_nodes, str | bytes):
            for entry in raw_nodes:
                if not isinstance(entry, Mapping):
                    continue
                node_id = entry.get("id")
                if not isinstance(node_id, str) or not node_id:
                    continue
                existing = records.get(node_id, {})
                meta = entry.get("metadata")
                existing_meta = existing.get("metadata")
                resolved_meta: dict[str, object] = (
                    dict(meta)
                    if isinstance(meta, Mapping)
                    else dict(existing_meta)
                    if isinstance(existing_meta, Mapping)
                    else {}
                )
                records[node_id] = {
                    "id": node_id,
                    "type": str(entry.get("type") or existing.get("type") or "EVENT"),
                    "content": str(entry.get("content") or existing.get("content") or ""),
                    "timestamp": _as_optional_str(entry.get("timestamp"))
                    or _as_optional_str(existing.get("timestamp")),
                    "source": _as_optional_str(entry.get("source"))
                    or _as_optional_str(existing.get("source")),
                    "dia_id": _as_optional_str(entry.get("dia_id"))
                    or _as_optional_str(existing.get("dia_id")),
                    "speaker": _as_optional_str(entry.get("speaker"))
                    or _as_optional_str(existing.get("speaker")),
                    "metadata": resolved_meta,
                }
    return records


def build_memory_activation(
    *,
    query: str,
    mode: str,
    consumer: str,
    top_k: int,
    raw: object,
    memories: Sequence[PublicMemoryItem],
    supporting_memories: Sequence[PublicMemoryItem],
    trace: Mapping[str, object],
) -> MemoryActivation:
    """Normalize backend query traces into a self-contained activation snapshot."""
    raw_map = raw if isinstance(raw, Mapping) else None
    records = _collect_node_records(raw_map, memories, supporting_memories)

    memory_ids = [item["id"] for item in memories if isinstance(item.get("id"), str) and item["id"]]
    support_item_ids = [
        item["id"] for item in supporting_memories if isinstance(item.get("id"), str) and item["id"]
    ]

    if raw_map is not None:
        seed_ids = [nid for nid in _as_str_list(raw_map.get("seed_ids")) if nid in records]
        visited_ids = [nid for nid in _as_str_list(raw_map.get("visited_order")) if nid in records]
        graph_selected_ids = [
            nid for nid in _as_str_list(raw_map.get("graph_selected_ids")) if nid in records
        ]
        support_ids = [nid for nid in _as_str_list(raw_map.get("support_ids")) if nid in records]
        context_ids = [nid for nid in _as_str_list(raw_map.get("context_ids")) if nid in records]
        if not visited_ids:
            visited_ids = list(dict.fromkeys([*seed_ids, *graph_selected_ids]))
        if not graph_selected_ids:
            graph_selected_ids = list(memory_ids)
        if not support_ids:
            support_ids = list(support_item_ids)
        if not context_ids:
            context_ids = list(dict.fromkeys([*graph_selected_ids, *support_ids]))
        raw_scores = raw_map.get("scores")
        scores_map: dict[str, float] = (
            {
                str(k): float(v)
                for k, v in raw_scores.items()
                if isinstance(k, str) and isinstance(v, int | float) and not isinstance(v, bool)
            }
            if isinstance(raw_scores, Mapping)
            else {}
        )
        raw_paths = raw_map.get("paths")
        paths_map: dict[str, list[str]] = (
            {str(k): _as_str_list(v) for k, v in raw_paths.items() if isinstance(k, str)}
            if isinstance(raw_paths, Mapping)
            else {}
        )
        raw_edges = raw_map.get("traversed_edges")
        edges: list[ActivationEdge] = []
        if isinstance(raw_edges, Sequence) and not isinstance(raw_edges, str | bytes):
            for idx, edge in enumerate(raw_edges):
                if not isinstance(edge, Mapping):
                    continue
                src = edge.get("source")
                tgt = edge.get("target")
                if (
                    not isinstance(src, str)
                    or not isinstance(tgt, str)
                    or src not in records
                    or tgt not in records
                ):
                    continue
                link_id = _as_optional_str(edge.get("link_id")) or f"edge_{idx}_{src}_{tgt}"
                edges.append(
                    {
                        "id": link_id,
                        "source": src,
                        "target": tgt,
                        "relation": str(edge.get("relation") or "semantic").lower(),
                        "hop": max(1, _as_int(edge.get("hop"), 1)),
                        "score": _as_optional_float(edge.get("score")),
                    }
                )
        resolved_top_k = _as_int(raw_map.get("top_k"), top_k)
        graph_node_count = _as_int(raw_map.get("graph_node_count"), len(records))
        graph_edge_count = _as_int(raw_map.get("graph_edge_count"), len(edges))
    else:
        seed_ids = list(dict.fromkeys(memory_ids))
        visited_ids = list(seed_ids)
        graph_selected_ids = list(seed_ids)
        support_ids = list(dict.fromkeys(support_item_ids))
        context_ids = list(dict.fromkeys([*graph_selected_ids, *support_ids]))
        scores_map = {}
        paths_map = {nid: [nid] for nid in visited_ids}
        edges = []
        resolved_top_k = top_k
        graph_node_count = len(records)
        graph_edge_count = 0

    seed_set = set(seed_ids)
    rank_map = {nid: index + 1 for index, nid in enumerate(visited_ids)}
    top_k_set = set(graph_selected_ids)
    support_set = set(support_ids)
    context_set = set(context_ids)
    edge_hop_map = {edge["target"]: edge["hop"] for edge in edges}

    ordered_ids = list(
        dict.fromkeys(
            [
                *seed_ids,
                *visited_ids,
                *graph_selected_ids,
                *support_ids,
                *context_ids,
                *records.keys(),
            ]
        )
    )

    nodes: list[ActivationNode] = []
    for node_id in ordered_ids:
        record = records.get(node_id)
        if record is None:
            continue
        path = paths_map.get(node_id) or ([node_id] if node_id in seed_set else [])
        hop: int | None
        if node_id in seed_set:
            hop = 0
        elif node_id in edge_hop_map:
            hop = edge_hop_map[node_id]
        elif path:
            hop = max(0, len(path) - 1)
        elif node_id in rank_map:
            hop = 0
        else:
            hop = None
        node: ActivationNode = {
            "id": node_id,
            "type": str(record.get("type") or "EVENT"),
            "content": str(record.get("content") or ""),
            "timestamp": _as_optional_str(record.get("timestamp")),
            "source": _as_optional_str(record.get("source")),
            "dia_id": _as_optional_str(record.get("dia_id")),
            "speaker": _as_optional_str(record.get("speaker")),
            "hop": hop,
            "score": scores_map.get(node_id),
            "graph_rank": rank_map.get(node_id),
            "is_seed": node_id in seed_set,
            "in_graph_top_k": node_id in top_k_set,
            "in_support": node_id in support_set,
            "in_context": node_id in context_set,
            "path": list(path),
        }
        metadata = record.get("metadata")
        if isinstance(metadata, dict) and metadata:
            node["metadata"] = metadata
        nodes.append(node)

    degraded = bool(trace.get("degraded"))
    status = "degraded" if degraded else ("ready" if nodes else "empty")
    latency_ms = round(_as_float(trace.get("latency_seconds")) * 1000.0, 2)
    support_ms = round(_as_float(trace.get("support_seconds")) * 1000.0, 2)
    depth = _as_int(
        trace.get("retrieval_depth"),
        max((edge["hop"] for edge in edges), default=0),
    )

    return {
        "activation_id": new_memory_activation_id(),
        "occurred_at": time.time(),
        "query": str(query)[:500],
        "mode": str(trace.get("mode") or mode),
        "consumer": consumer,
        "status": status,
        "depth": depth,
        "stopping_decision": str(trace.get("stopping_decision") or ""),
        "latency_ms": latency_ms,
        "support_ms": support_ms,
        "top_k": resolved_top_k,
        "graph_node_count": graph_node_count,
        "graph_edge_count": graph_edge_count,
        "seed_ids": seed_ids,
        "visited_ids": visited_ids,
        "graph_selected_ids": graph_selected_ids,
        "support_ids": support_ids,
        "context_ids": context_ids,
        "nodes": nodes,
        "edges": edges,
    }
