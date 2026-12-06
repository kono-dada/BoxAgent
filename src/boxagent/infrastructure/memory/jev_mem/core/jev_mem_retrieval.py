"""Jev routing and batched traversal over MAGMA's existing graph and vectors."""

import hashlib
import math
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from typing import TYPE_CHECKING

import numpy as np
from numpy.typing import NDArray

from .graph_db import LinkStatus, NetworkXGraphDB
from .jev_client import CallBudget, JevBudgetExhausted, JevClient, JevUnavailable
from .jev_mem_config import JevMemConfig
from .jev_questions import routing_questions, stopping_questions, traversal_questions
from .jev_mem_policies import (
    GraphNeeds,
    allocate_graph_budgets,
    cosine,
    is_aggregation_query,
    is_retrievable_node,
    node_state,
    timestamp_value,
)
from .traversal_frontier import Candidate, GraphNode, select_neighbors
from .trg_memory import QueryContext


if TYPE_CHECKING:
    from .query_engine import QueryEngine
    from .vector_db import VectorDBInterface


def _entity_degree_map(graph: NetworkXGraphDB) -> dict[str, int]:
    key = (len(graph.nodes), len(graph.links))
    cached = graph.entity_degree_cache
    if cached is None or cached[0] != key:
        degrees: Counter[str] = Counter()
        for link in graph.links.values():
            if (link.link_type.value.lower() == "entity"
                    and link.metadata.get("status") in (None, LinkStatus.ACTIVE, "ACTIVE")):
                degrees.update({link.source_node_id, link.target_node_id})
        cached = key, dict(degrees)
        graph.entity_degree_cache = cached
    return cached[1]


def _session_key(node: GraphNode) -> tuple[str, str] | None:
    session = node.attributes.get("session_id")
    if not isinstance(session, (str, int)) or session == "":
        return None
    return str(node.attributes.get("source") or ""), str(session)


def _seed_anchors(
    anchors: Sequence[tuple[GraphNode, float]], limit: int, *, diverse: bool
) -> list[GraphNode]:
    eligible = [node for node, _ in anchors if is_retrievable_node(node)]
    if not diverse:
        return eligible[:limit]
    counts: Counter[tuple[str, str]] = Counter()
    selected: dict[str, GraphNode] = {}
    eligible = [node for node in eligible if node.attributes.get("source_episode_status") != "pending"]
    for node in eligible:
        if len(selected) == limit:
            break
        session = _session_key(node)
        if session is not None:
            if counts[session] >= 2:
                continue
            counts[session] += 1
        selected[node.node_id] = node
    for node in eligible:
        if len(selected) == limit:
            break
        selected.setdefault(node.node_id, node)
    return list(selected.values())


def _fill_new_sessions(
    graph: NetworkXGraphDB, vectors: "VectorDBInterface", query_vector: NDArray[np.floating],
    nodes: dict[str, GraphNode], scores: dict[str, float], paths: dict[str, list[str]], top_k: int,
) -> int:
    represented = {_session_key(node) for node in nodes.values()}
    added = 0
    for node_id, _, _ in vectors.search(query_vector, k=min(160, max(top_k * 3, 120))):
        node = graph.get_node(node_id)
        if (node is None or not is_retrievable_node(node)
                or node.attributes.get("source_episode_status") == "pending"):
            continue
        session = _session_key(node)
        if session is None or session in represented:
            continue
        similarity = cosine(query_vector, getattr(node, "embedding_vector", None))
        if similarity < 0.25:
            continue
        nodes[node_id] = node
        scores[node_id] = max(similarity, 0.35)
        paths[node_id] = [node_id]
        represented.add(session)
        added += 1
        if added == 12:
            break
    return added


def _select_diverse(
    ranked: list[str], nodes: dict[str, GraphNode], top_k: int
) -> list[str]:
    representatives: dict[tuple[str, str], str] = {}
    for node_id in ranked:
        session = _session_key(nodes[node_id])
        if session is not None:
            representatives.setdefault(session, node_id)
            if len(representatives) == top_k:
                break
    selected = set(representatives.values())
    for node_id in ranked:
        if len(selected) == top_k:
            break
        selected.add(node_id)
    return [node_id for node_id in ranked if node_id in selected]


class RetrievalController:
    def __init__(self, engine: "QueryEngine", client: JevClient, config: JevMemConfig) -> None:
        self.engine, self.client, self.config = engine, client, config

    def query(self, question: str, top_k: int) -> tuple[QueryContext, str]:
        if top_k < 1:
            raise ValueError("top_k must be positive")
        queued = time.monotonic()
        with self.client.retrieval_slot():
            queue_seconds = time.monotonic() - queued
            context, answer_context = self._query(question, top_k)
            context.metadata["retrieval_queue_seconds"] = queue_seconds
            return context, answer_context

    def _rank_second_hop(
        self, question: str, batch: list[Candidate], selected: list[GraphNode],
        needs: GraphNeeds, temporal: bool, budget: CallBudget,
    ) -> dict[str, float]:
        scores = {candidate.node.node_id: candidate.priority for candidate in batch}
        count = self.config.second_hop_jev_candidates
        if not count or not batch or budget.calls >= budget.maximum_calls:
            return scores
        shortlist = sorted(batch, key=lambda c: (-c.priority, c.node.node_id))[:count]
        questions = {
            f"candidate_{index}_{field}": prompt
            for index in range(len(shortlist))
            for field, prompt in traversal_questions(index).items()
        }
        request_budget = CallBudget(1, budget.deadline)
        try:
            result = self.client.evaluate(
                "traversal",
                {
                    "query": question,
                    "evidence": [node_state(node, include_temporal=temporal) for node in selected],
                    "candidates": [
                        {**node_state(item.node, include_temporal=temporal),
                         "relation": item.link.to_dict()["properties"], "graph": item.relation,
                         "source_id": item.link.source_node_id, "target_id": item.link.target_node_id}
                        for item in shortlist
                    ],
                },
                questions,
                mock_values=dict.fromkeys(questions, 0.5),
                budget=request_budget,
            )
        except JevUnavailable:
            return scores
        finally:
            budget.calls += request_budget.calls
            budget.cache_hits += request_budget.cache_hits
            budget.fallback_events.extend(request_budget.fallback_events)
        if result is None or set(result.values) != set(questions):
            return scores
        weights = self.config.transition_weights[1:]

        def jev_rank(entry: tuple[int, Candidate]) -> tuple[float, str]:
            index, candidate = entry
            prefix = f"candidate_{index}_"
            values = result.values
            components = (
                values[prefix + "relevance"],
                getattr(needs, candidate.relation) * values[prefix + "relation_usefulness"],
                values[prefix + "new_information"],
                (candidate.strength + values[prefix + "supports_current_evidence"]) / 2,
            )
            score = sum(weight * value for weight, value in zip(weights, components, strict=True))
            return -score, candidate.node.node_id

        # Keep the local score scale and all candidates outside the shortlist stable.
        for (_, candidate), slot in zip(
            sorted(enumerate(shortlist), key=jev_rank), shortlist, strict=True
        ):
            scores[candidate.node.node_id] = slot.priority
        return scores

    def _query(self, question: str, top_k: int) -> tuple[QueryContext, str]:
        started = time.monotonic()
        cfg, trg = self.config, self.engine.trg
        budget = CallBudget(cfg.maximum_jev_calls, started + cfg.max_latency_seconds)
        prompts = routing_questions()
        from .temporal_parser import TemporalParser
        temporal_query = TemporalParser().is_temporal_question(question)
        intent = self.engine.detect_query_intent(question)
        baseline = dict(semantic=0.7, temporal=0.8 if intent == "WHEN" else 0.2,
                        causal=0.8 if intent == "WHY" else 0.2, entity=0.6,
                        multi_hop_need=0.5, recency_importance=0.2)
        route = self.client.evaluate("routing", {"query": question}, prompts, mock_values=baseline, budget=budget)
        needs = GraphNeeds(**(route.values if route else baseline))
        depth_limit = min(cfg.maximum_depth, max(1, math.ceil(cfg.maximum_depth * needs.multi_hop_need)))
        agg_flag = cfg.session_diversity_enabled and (
            is_aggregation_query(question) or needs.multi_hop_need >= 0.65
        )
        allocations = allocate_graph_budgets(needs, cfg)
        # Preserve the existing edge ablations as well as independent write/read switches.
        if self.engine.ablation_config.get("no_causal"):
            allocations["causal"] = 0
        if self.engine.ablation_config.get("no_temporal"):
            allocations["temporal"] = 0
        if self.engine.ablation_config.get("basic_retrieval"):
            allocations = dict.fromkeys(allocations, 0)
        used = dict.fromkeys(allocations, 0)
        nodes: dict[str, GraphNode] = {}
        scores: dict[str, float] = {}
        paths: dict[str, list[str]] = {}
        edges_examined = depth = 0
        stop_reason = "no_evidence"
        stopping = []
        query_vector = None
        # Use MAGMA's vector anchors without running its uncontrolled traversal first.
        if budget.remaining_seconds() > 0:
            enriched = trg.keyword_enricher.enrich_query(question)
            if hasattr(trg.encoder, "encode_with_timeout"):
                embedding = trg.encoder.encode_with_timeout(enriched, budget.remaining_seconds())
            else:
                embedding = getattr(trg.encoder, "encode_query", trg.encoder.encode)(enriched)
            query_vector = np.asarray(embedding).reshape(-1)
            if budget.remaining_seconds() > 0:
                ranked = []
                vectors = trg.vector_db.search(query_vector, k=min(cfg.maximum_nodes, max(top_k, cfg.anchor_count)))
                vector_nodes = [trg.graph_db.get_node(node_id) for node_id, _, _ in vectors]
                ranked.append([n for n in vector_nodes
                               if n is not None and is_retrievable_node(n)])
                keyword_search = self.engine._temporal_keyword_search if temporal_query else self.engine._keyword_search
                ranked.append(keyword_search(question, limit=cfg.maximum_nodes))
                anchors = self.engine._rrf_fusion(ranked)
                seed_limit = min(cfg.anchor_count, cfg.maximum_nodes, top_k)
                for node in _seed_anchors(anchors, seed_limit, diverse=agg_flag):
                    nodes[node.node_id] = node
                    scores[node.node_id] = cosine(query_vector, getattr(node, "embedding_vector", None))
                    paths[node.node_id] = [node.node_id]
        seed_ids = list(nodes.keys())
        frontier = list(nodes.values())
        bounded = cfg.traversal_policy != "legacy"
        degrees = _entity_degree_map(trg.graph_db) if bounded and cfg.entity_hub_damping else None

        def entity_degree(node_id: str) -> int:
            return degrees.get(node_id, 0) if degrees is not None else 0

        reserve = cfg.traversal_policy in ("reserved", "balanced") and depth_limit >= 2
        considered = set(nodes)
        traversed_edges = []
        similarity_cache: dict[str, float] = {}
        stage_counts: list[int] = []
        neighbor_scan_seconds = 0.0
        traversal_decision_seconds = 0.0

        def similarity_of(node: GraphNode) -> float:
            if node.node_id not in similarity_cache:
                similarity_cache[node.node_id] = cosine(query_vector, getattr(node, "embedding_vector", None))
            return similarity_cache[node.node_id]

        # Evaluate sufficiency on the actual evidence that will be sent to System Two.
        while nodes:
            selected = sorted(nodes, key=lambda key: (-scores[key], key))[:top_k]
            if budget.remaining_seconds() <= 0:
                stop_reason = "max_latency"
                break
            if budget.calls >= cfg.maximum_jev_calls and not (reserve and depth == 1):
                stop_reason = "max_jev_calls"
                break
            if cfg.stopping_enabled and (not bounded or depth == 0):
                prompts = stopping_questions()
                try:
                    decision = self.client.evaluate("stopping", {"query": question,
                        "evidence": [node_state(nodes[key], include_temporal=temporal_query) for key in selected], "depth": depth}, prompts,
                        mock_values=dict(evidence_sufficient=0.9 if depth else 0.3, continue_useful=0.2 if depth else 0.8,
                                         missing_evidence=0.1 if depth else 0.7, contradiction=0.0), budget=budget)
                except JevBudgetExhausted:
                    stop_reason = "max_latency" if budget.remaining_seconds() <= 0 else "max_jev_calls"
                    break
                if decision:
                    s = decision.values
                    stopping.append(s)
                    if (s["evidence_sufficient"] >= cfg.evidence_sufficient_threshold
                            and s["missing_evidence"] < cfg.continue_threshold and s["contradiction"] < cfg.continue_threshold):
                        stop_reason = "evidence_sufficient"
                        break
                    if s["continue_useful"] < cfg.continue_threshold:
                        stop_reason = "further_retrieval_unhelpful"
                        break
            if budget.calls >= cfg.maximum_jev_calls and not (reserve and depth == 1):
                stop_reason = "max_jev_calls"
                break
            if len(nodes) >= cfg.maximum_nodes:
                stop_reason = "max_nodes"
                break
            if depth >= depth_limit:
                stop_reason = "max_depth"
                break
            if not any(used[g] < allocations[g] for g in allocations):
                stop_reason = "graph_budget_exhausted"
                break
            scan_started = time.monotonic()
            if bounded:
                remaining = {g: allocations[g] - used[g] for g in allocations}
                scan_limit = cfg.maximum_edges - edges_examined
                count = cfg.beam_width
                if depth == 0:
                    count = cfg.beam_width * 2
                    if not self.client.native_batch and cfg.decision_backend == "jev":
                        count = min(count, self.client.MAX_QUESTIONS_PER_CALL // 4 * cfg.traversal_concurrency)
                    if reserve:
                        remaining = {g: (v + 1) // 2 for g, v in remaining.items()}
                        scan_limit = (scan_limit + 1) // 2
                batch, scanned = select_neighbors(
                    frontier, considered, remaining, needs, trg.graph_db.iter_neighbors, similarity_of,
                    budget.remaining_seconds, scan_limit, min(count, cfg.maximum_nodes - len(nodes)),
                    balance_relations=cfg.traversal_policy == "balanced",
                    entity_degree=entity_degree if degrees is not None else None,
                )
                neighbor_scan_seconds += time.monotonic() - scan_started
                edges_examined += scanned
                stage_counts.append(len(batch))
                for candidate in batch:
                    used[candidate.relation] += 1
                    considered.add(candidate.node.node_id)
                if depth == 1:
                    decision_started = time.monotonic()
                    second_hop_scores = self._rank_second_hop(
                        question, batch, [nodes[key] for key in selected],
                        needs, temporal_query, budget,
                    )
                    traversal_decision_seconds += time.monotonic() - decision_started
                    for candidate in batch:
                        key = candidate.node.node_id
                        nodes[key] = candidate.node
                        scores[key] = second_hop_scores[key]
                        paths[key] = [*paths[candidate.parent], key]
                        traversed_edges.append({
                            "source": candidate.parent,
                            "target": key,
                            "relation": candidate.relation,
                            "hop": depth + 1,
                            "link_id": str(getattr(candidate.link, "link_id", "")),
                            "score": round(float(scores[key]), 4),
                        })
                    depth += int(bool(batch))
                    stop_reason = "local_second_hop" if batch else "frontier_exhausted"
                    break
                proposals = {c.node.node_id: (c.node, c.link, c.parent, c.relation, c.strength)
                             for c in batch}
            else:
                proposals = {}
                for parent in frontier:
                    for node, link in trg.graph_db.get_neighbors(parent.node_id):
                        if edges_examined >= cfg.maximum_edges or budget.remaining_seconds() <= 0:
                            break
                        edges_examined += 1
                        graph = link.link_type.value.lower()
                        if (node.node_id in nodes or not is_retrievable_node(node)
                                or used[graph] >= allocations[graph]):
                            continue
                        if link.metadata.get("status") not in (None, LinkStatus.ACTIVE, "ACTIVE"):
                            continue
                        # A graph budget counts candidate expansions, shared across all rounds.
                        used[graph] += 1
                        structural = float(link.properties.get("probability", link.properties.get("confidence", 0.5)))
                        structural = max(0.0, min(1.0, structural))
                        item = (node, link, parent.node_id, graph, structural)
                        previous = proposals.get(node.node_id)
                        if previous is None or structural > previous[4]:
                            proposals[node.node_id] = item
                    if edges_examined >= cfg.maximum_edges or budget.remaining_seconds() <= 0:
                        break
                neighbor_scan_seconds += time.monotonic() - scan_started
            if budget.remaining_seconds() <= 0:
                stop_reason = "max_latency"
                break
            if not proposals:
                stop_reason = "max_edges" if edges_examined >= cfg.maximum_edges else "frontier_exhausted"
                break
            items = list(proposals.values())
            questions, defaults = {}, {}
            for i, (node, link, parent, graph, structural) in enumerate(items):
                prefix = f"candidate_{i}_"
                prompts = traversal_questions(i)
                for field, prompt in prompts.items():
                    questions[prefix + field] = prompt
                    defaults[prefix + field] = similarity_of(node) if field == "relevance" else 0.5
            decision_started = time.monotonic()
            try:
                result = self.client.evaluate("traversal", {"query": question,
                    "evidence": [node_state(nodes[key], include_temporal=temporal_query) for key in selected],
                    "candidates": [{**node_state(n, include_temporal=temporal_query), "relation": link.to_dict()["properties"],
                                    "graph": graph, "source_id": link.source_node_id, "target_id": link.target_node_id}
                                   for n, link, _, graph, _ in items]}, questions, mock_values=defaults, budget=budget)
            except JevBudgetExhausted:
                stop_reason = "max_latency" if budget.remaining_seconds() <= 0 else "max_jev_calls"
                break
            finally:
                traversal_decision_seconds += time.monotonic() - decision_started
            values = result.values if result else defaults
            observed_times = [timestamp_value(moment) for n in nodes.values()
                              if (moment := getattr(n, "timestamp", None) or getattr(n, "start_timestamp", None))]
            latest_observation = max(observed_times, default=None)
            weighted = []
            for i, (node, link, parent, graph, structural) in enumerate(items):
                p = f"candidate_{i}_"
                if p + "supports_current_evidence" not in values:
                    # Four adjacent questions per candidate; retain only fully scored groups.
                    continue
                similarity = similarity_of(node)
                novelty = values[p + "new_information"]
                relation_fit = getattr(needs, graph) * values[p + "relation_usefulness"]
                support = (structural + values[p + "supports_current_evidence"]) / 2
                components = (similarity, values[p + "relevance"], relation_fit, novelty, support)
                score = sum(w * s for w, s in zip(cfg.transition_weights, components)) / sum(cfg.transition_weights)
                candidate_time = timestamp_value(getattr(node, "timestamp", None) or getattr(node, "start_timestamp", None))
                if latest_observation is not None and candidate_time is not None:
                    recency = 1 / (1 + max(0, latest_observation - candidate_time) / 86400)
                    score = (score + 0.1 * needs.recency_importance * recency) / (1 + 0.1 * needs.recency_importance)
                weighted.append((score, node.node_id, node, parent))
            weighted.sort(key=lambda item: (-item[0], item[1]))
            frontier = []
            width = min(cfg.beam_width, cfg.maximum_nodes - len(nodes))
            for score, node_id, node, parent in weighted[:width]:
                nodes[node_id], scores[node_id] = node, score
                paths[node_id] = paths[parent] + [node_id]
                frontier.append(node)
                _, link, _, graph, _ = proposals[node_id]
                traversed_edges.append({
                    "source": parent,
                    "target": node_id,
                    "relation": graph,
                    "hop": depth + 1,
                    "link_id": str(getattr(link, "link_id", "")),
                    "score": round(float(score), 4),
                })
            depth += 1
            stop_reason = "frontier_exhausted"
            if not frontier:
                break
            if bounded and not reserve:
                stop_reason = "traversal_batch_complete"
                break
        if budget.remaining_seconds() <= 0:
            stop_reason = "max_latency"
        added = 0
        if agg_flag and query_vector is not None:
            added = _fill_new_sessions(trg.graph_db, trg.vector_db, query_vector, nodes, scores,
                                       paths, top_k)
        all_ranked = sorted(nodes, key=lambda key: (-scores[key], key))
        selected = _select_diverse(all_ranked, nodes, top_k) if agg_flag else all_ranked[:top_k]
        chosen = [nodes[key] for key in selected]
        metadata = {"controller": "jev-mem", "decision_backend": cfg.decision_backend, "query_id": hashlib.sha256(question.encode()).hexdigest()[:16],
                    "graph_needs": asdict(needs), "graph_budgets": allocations,
                    "graph_budget_used": used, "nodes_visited": len(nodes), "edges_examined": edges_examined,
                    "jev_calls": budget.calls, "jev_cache_hits": budget.cache_hits, "llm_calls": 0,
                    "retrieval_depth": depth, "depth_limit": depth_limit, "latency_seconds": time.monotonic() - started,
                    "stopping_decision": stop_reason, "stopping_scores": stopping,
                    "fallback_events": budget.fallback_events, "top_k_returned": len(chosen)}
        metadata["retrieved_dia_ids"] = [n.attributes.get("dia_id") for n in chosen if n.attributes.get("dia_id")]
        metadata["traversal_policy"] = cfg.traversal_policy
        metadata["entity_hub_damping"] = cfg.entity_hub_damping
        metadata["aggregation_query"] = agg_flag
        metadata["session_diversity_added"] = added
        metadata["neighbor_scan_seconds"] = neighbor_scan_seconds
        metadata["traversal_decision_seconds"] = traversal_decision_seconds
        metadata["unique_candidates_per_stage"] = stage_counts
        metadata["returned_path_hops"] = [len(paths[key]) - 1 for key in selected]
        if temporal_query:
            metadata["temporal_evidence_policy"] = "anchored-dialogue-v1"
        answer_context = self.engine.answer_formatter.format_context_for_qa(chosen, question)
        context = QueryContext(question, chosen, [paths[key] for key in selected], answer_context, metadata)
        self.client.audit.emit("query", **metadata)
        context.metadata["_activation"] = {
            "seed_ids": seed_ids,
            "visited_order": all_ranked,
            "graph_selected_ids": selected,
            "scores": {key: round(float(scores[key]), 6) for key in all_ranked},
            "paths": {key: list(paths[key]) for key in all_ranked},
            "traversed_edges": traversed_edges,
            "top_k": top_k,
            "graph_node_count": len(trg.graph_db.nodes),
            "graph_edge_count": len(trg.graph_db.links),
        }
        trg.stats['queries_processed'] += 1
        return context, answer_context
