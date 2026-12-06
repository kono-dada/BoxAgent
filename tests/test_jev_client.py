"""JevClient 分批与时间排序；需要 Jev-Mem 解释器（含 typesafe_sdk），主测试环境自动跳过。

    .runtime/jev-mem-venv/bin/python -m pytest tests/test_jev_client.py
"""

import hashlib
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from threading import Barrier
from time import monotonic
from unittest.mock import Mock, patch

try:
    from typesafe_sdk import Choice, Noul, TypeSafeAPIError

    from boxagent.infrastructure.memory.jev_mem.core.jev_client import (
        CallBudget,
        JevBudgetExhausted,
        JevClient,
        JevUnavailable,
        MemoryTypeCache,
        ProbabilityResult,
        content_filter_body,
    )
    from boxagent.infrastructure.memory.jev_mem.core.jev_mem_config import JevMemConfig
    from boxagent.infrastructure.memory.jev_mem.core.jev_mem_policies import (
        MemoryAdmission,
        MemoryTypeScores,
    )
    from boxagent.infrastructure.memory.jev_mem.core.memory_builder import (
        MemoryAdmissionUnavailable,
        MemoryBuilder,
        MemoryWriteUnavailable,
    )
    from boxagent.infrastructure.memory.jev_mem.core.trg_memory import _time_key
except ModuleNotFoundError:  # pragma: no cover - main venv lacks the SDK
    JevClient = None


@unittest.skipIf(JevClient is None, "需要 Jev-Mem 解释器")
class JevClientBatchingTests(unittest.TestCase):
    def setUp(self):
        self.client = JevClient(JevMemConfig(jev_base_url="https://example.aliyuncs.com",
                                             max_retries=0, cache_size=0), api_key="k")
        self.calls = []

        def once(operation, state, questions, *, mock_values=None, budget=None):
            self.calls.append(list(questions))
            return ProbabilityResult({name: 0.5 for name in questions}, "jev",
                                     model="decision-model-preview", usage={"input_tokens": 10})

        self.client._evaluate_once = once

    def questions(self, count):
        return {f"q{i}": Noul(instructions=f"Is `x` about {i}?") for i in range(count)}

    def test_bounded_traversal_stops_after_one_remote_batch_and_one_local_hop(self) -> None:
        from boxagent.infrastructure.memory.jev_mem.core.graph_db import (
            EventNode,
            Link,
            LinkType,
            NetworkXGraphDB,
        )
        from boxagent.infrastructure.memory.jev_mem.core.jev_mem_retrieval import (
            RetrievalController,
        )

        graph = NetworkXGraphDB()
        chain = [EventNode(node_id=k, content_narrative=k, embedding_vector=[1.0, 0.0])
                 for k in ("anchor", "bridge", "fact", "far")]
        for node in chain:
            graph.add_node(node)
        for a, b in zip(chain, chain[1:], strict=False):
            for kind in (LinkType.ENTITY, LinkType.SEMANTIC):
                graph.add_link(Link(source_node_id=a.node_id, target_node_id=b.node_id,
                                    link_type=kind))
        engine = Mock()
        engine.trg.graph_db = graph
        engine.trg.encoder.encode_with_timeout.return_value = [1.0, 0.0]
        engine.trg.vector_db.search.return_value = [("anchor", 1.0, {})]
        engine.trg.stats = {"queries_processed": 0}
        engine._rrf_fusion.return_value = [(chain[0], 1.0)]
        engine.ablation_config = {}
        config = JevMemConfig(jev_mock=True, traversal_policy="balanced", maximum_jev_calls=3,
                              traversal_concurrency=2, anchor_count=1, maximum_depth=6)
        with JevClient(config) as client, patch.object(
            client, "evaluate", wraps=client.evaluate
        ) as calls:
            context, _ = RetrievalController(engine, client, config).query("Which fact?", 6)
        self.assertEqual([call.args[0] for call in calls.call_args_list],
                         ["routing", "stopping", "traversal"])
        self.assertEqual(context.metadata["unique_candidates_per_stage"], [1, 1])
        self.assertEqual(sum(context.metadata["graph_budget_used"].values()), 2)
        self.assertIn(["anchor", "bridge", "fact"], context.traversal_paths)
        self.assertNotIn("far", [n.node_id for n in context.anchor_nodes])
        activation = context.metadata["_activation"]
        self.assertEqual(activation["seed_ids"], ["anchor"])
        self.assertEqual(
            [(e["source"], e["target"], e["hop"]) for e in activation["traversed_edges"]],
            [("anchor", "bridge", 1), ("bridge", "fact", 2)],
        )
        self.assertNotIn("far", activation["visited_order"])

    def test_entity_damping_prefers_rare_neighbor_in_frontier_and_controller(self) -> None:
        from boxagent.infrastructure.memory.jev_mem.core.graph_db import (
            EventNode,
            Link,
            LinkStatus,
            LinkType,
            NetworkXGraphDB,
        )
        from boxagent.infrastructure.memory.jev_mem.core.jev_mem_policies import GraphNeeds
        from boxagent.infrastructure.memory.jev_mem.core.jev_mem_retrieval import (
            RetrievalController,
            _entity_degree_map,
        )
        from boxagent.infrastructure.memory.jev_mem.core.traversal_frontier import select_neighbors

        graph = NetworkXGraphDB()
        for key in ("start", "hub", "rare", *(f"tail-{i}" for i in range(12))):
            graph.add_node(EventNode(node_id=key, embedding_vector=[1.0, 0.0]))
        for source, target, strength in (
            ("start", "hub", 1.0), ("start", "rare", 0.8),
            *(("hub", f"tail-{i}", 1.0) for i in range(12)),
        ):
            graph.add_link(Link(
                source_node_id=source, target_node_id=target, link_type=LinkType.ENTITY,
                properties={"confidence": strength},
            ))
        inactive = graph.add_link(Link(
            source_node_id="rare", target_node_id="tail-0", link_type=LinkType.ENTITY,
            metadata={"status": LinkStatus.PENDING},
        ))
        degrees = _entity_degree_map(graph)
        self.assertEqual((degrees["hub"], degrees["rare"]), (13, 1))
        self.assertIs(_entity_degree_map(graph), degrees)
        graph.update_link(inactive, {"metadata": {"status": LinkStatus.ACTIVE}})
        self.assertEqual(_entity_degree_map(graph)["rare"], 2)
        graph.delete_link(inactive)
        start = graph.get_node("start")
        assert start is not None

        def degree(node_id: str) -> int:
            return degrees.get(node_id, 0)

        def similarity(_node: EventNode) -> float:
            return 1.0

        def remaining() -> float:
            return 100.0

        for damp, winner in ((False, "hub"), (True, "rare")):
            with self.subTest(damping=damp):
                candidates, _ = select_neighbors(
                    [start], {"start"}, {"entity": 2}, GraphNeeds(0, 0, 0, 1, 1, 0),
                    graph.iter_neighbors, similarity, remaining, 20, 1,
                    balance_relations=True, entity_degree=degree if damp else None,
                )
                self.assertEqual([c.node.node_id for c in candidates], [winner])
                engine = Mock()
                engine.trg.graph_db = graph
                engine.trg.encoder.encode_with_timeout.return_value = [1.0, 0.0]
                engine.trg.vector_db.search.return_value = [("start", 1.0, {})]
                engine.trg.stats = {"queries_processed": 0}
                engine._rrf_fusion.return_value = [(start, 1.0)]
                engine.ablation_config = {}
                config = JevMemConfig(
                    jev_mock=True, traversal_policy="balanced", maximum_depth=1, anchor_count=1,
                    beam_width=1, stopping_enabled=False, entity_hub_damping=damp,
                )
                with JevClient(config) as client:
                    context, _ = RetrievalController(engine, client, config).query("Which fact?", 2)
                self.assertEqual([node.node_id for node in context.anchor_nodes], ["start", winner])
                self.assertEqual(context.metadata["entity_hub_damping"], damp)

    def test_aggregation_diversifies_seeds_and_fills_sessions_locally(self) -> None:
        from boxagent.infrastructure.memory.jev_mem.core.graph_db import EventNode, NetworkXGraphDB
        from boxagent.infrastructure.memory.jev_mem.core.jev_mem_policies import (
            is_aggregation_query,
        )
        from boxagent.infrastructure.memory.jev_mem.core.jev_mem_retrieval import (
            RetrievalController,
        )

        for question in ("Which other books did she read?", "What has Li visited?",
                         "How many places were there?", "她参加过哪些活动？", "他去过哪里？"):
            self.assertTrue(is_aggregation_query(question), question)
        self.assertFalse(is_aggregation_query("What is her job title?"))
        self.assertFalse(is_aggregation_query("她最喜欢的颜色是什么？"))

        graph = NetworkXGraphDB()
        for node_id, session_id, vector in (
            ("a1", 1, [1, 0]), ("a2", 1, [1, 0]), ("a3", 1, [1, 0]),
            ("b1", 2, [1, 0]), ("c1", 3, [0.4, 0.9]), ("d1", 4, [0, 1]),
            ("pending", 5, [1, 0]),
        ):
            attrs = {"source": "conv", "session_id": session_id}
            if node_id == "pending":
                attrs["source_episode_status"] = "pending"
            graph.add_node(EventNode(node_id=node_id, attributes=attrs, embedding_vector=vector))
        engine = Mock()
        engine.trg.graph_db = graph
        engine.trg.encoder.encode_with_timeout.return_value = [1.0, 0.0]
        engine.trg.vector_db.search.side_effect = [
            [("a1", 1.0, {})],
            [("pending", 1.0, {}), ("c1", 0.4, {}), ("d1", 0.0, {})],
        ]
        engine.trg.stats = {"queries_processed": 0}
        engine._rrf_fusion.return_value = [
            (graph.get_node(key), 1.0) for key in ("a1", "a2", "a3", "b1")
        ]
        engine.ablation_config = {}
        config = JevMemConfig(
            jev_mock=True, traversal_policy="balanced", maximum_depth=0,
            anchor_count=3, stopping_enabled=False, session_diversity_enabled=True,
        )
        with JevClient(config) as client, patch.object(
            client, "evaluate", wraps=client.evaluate,
        ) as decisions:
            context, _ = RetrievalController(engine, client, config).query(
                "Which places did they visit?", 3,
            )
        self.assertEqual([call.args[0] for call in decisions.call_args_list], ["routing"])
        self.assertEqual(engine.trg.vector_db.search.call_args.kwargs["k"], 120)
        self.assertEqual(context.metadata["_activation"]["seed_ids"], ["a1", "a2", "b1"])
        self.assertEqual([node.node_id for node in context.anchor_nodes], ["a1", "b1", "c1"])
        self.assertTrue(context.metadata["aggregation_query"])
        self.assertEqual(context.metadata["session_diversity_added"], 1)
        self.assertEqual(context.traversal_paths[-1], ["c1"])

    def test_second_hop_jev_reorders_four_candidates_with_one_call(self) -> None:
        from boxagent.infrastructure.memory.jev_mem.core.graph_db import EventNode, Link, LinkType
        from boxagent.infrastructure.memory.jev_mem.core.jev_mem_policies import GraphNeeds
        from boxagent.infrastructure.memory.jev_mem.core.jev_mem_retrieval import (
            RetrievalController,
        )
        from boxagent.infrastructure.memory.jev_mem.core.traversal_frontier import Candidate

        candidates = [
            Candidate(EventNode(node_id=str(i)), Link(link_type=LinkType.SEMANTIC),
                      "parent", "semantic", 0.5, (5 - i) / 10)
            for i in range(5)
        ]
        config = JevMemConfig(second_hop_jev_candidates=4)
        needs = GraphNeeds(semantic=1, temporal=0, causal=0, entity=0,
                           multi_hop_need=1, recency_importance=0)
        evaluation = Mock()

        def decide(
            _operation: str, _state: object, questions: dict[str, object], *,
            mock_values: dict[str, float], budget: CallBudget,
        ) -> ProbabilityResult:
            self.assertEqual(len(questions), 16)
            self.assertEqual(budget.maximum_calls, 1)
            budget.consume()
            return ProbabilityResult(
                {**mock_values, "candidate_3_relevance": 1.0}, "test"
            )

        evaluation.evaluate.side_effect = decide
        budget = CallBudget(5, monotonic() + 10)
        scores = RetrievalController(Mock(), evaluation, config)._rank_second_hop(
            "Which fact?", candidates, [], needs, False, budget,
        )
        self.assertEqual(scores["3"], 0.5)
        self.assertEqual(scores["4"], 0.1)
        self.assertEqual(budget.calls, 1)

        evaluation.evaluate.side_effect = JevUnavailable("fixture failure")
        fallback = RetrievalController(Mock(), evaluation, config)._rank_second_hop(
            "Which fact?", candidates, [], needs, False, budget,
        )
        self.assertEqual(fallback, {str(i): (5 - i) / 10 for i in range(5)})

    def test_neighbor_scan_honors_deadline_edge_limit_and_relation_quotas(self) -> None:
        from boxagent.infrastructure.memory.jev_mem.core.graph_db import EventNode, Link, LinkType
        from boxagent.infrastructure.memory.jev_mem.core.jev_mem_policies import GraphNeeds
        from boxagent.infrastructure.memory.jev_mem.core.traversal_frontier import select_neighbors

        parent = EventNode(node_id="parent")
        first = EventNode(node_id="first")
        second = EventNode(node_id="second")
        third = EventNode(node_id="third")
        pending = EventNode(node_id="pending", attributes={"source_episode_status": "pending"})
        semantic, entity = Link(link_type=LinkType.SEMANTIC), Link(link_type=LinkType.ENTITY)
        edges = [(pending, entity), (first, semantic), (first, entity), (second, semantic),
                 (third, entity)]
        args = ([parent], set(), {"entity": 1, "semantic": 1},
                GraphNeeds(1, 0, 0, 1, 1, 0), lambda _: edges, lambda _: 0.5)
        batch, scanned = select_neighbors(*args, lambda: 1.0, 4, 2, balance_relations=True)
        self.assertEqual(scanned, 4)
        self.assertEqual({c.node.node_id for c in batch}, {"first", "second"})
        self.assertEqual({c.relation for c in batch}, {"entity", "semantic"})
        self.assertEqual(select_neighbors(*args, lambda: 0.0, 10, 4), ([], 0))

    def test_choice_accepts_only_explainable_rounding_error(self) -> None:
        options = dict.fromkeys(("keep_separate", "merge", "promote", "uncertain"), "example")
        question = Choice(instructions="Choose a representation", criteria=options)
        probs = dict(zip(options, (.62, .12, .03, .22), strict=True))
        answer = {"type": "choice", "probabilities": probs, "choice": "keep_separate",
                  "confidence": .5}
        raw = {"answers": {"representation": answer}}
        _, choices = JevClient._validate(raw, {"representation": question})
        self.assertAlmostEqual(sum(choices["representation"].probabilities.values()), 1)
        self.assertEqual(choices["representation"].choice, "keep_separate")
        for invalid in (.12, .2143):
            probs["uncertain"] = invalid
            with self.assertRaisesRegex(ValueError, "sum to one"):
                JevClient._validate(raw, {"representation": question})

    def test_official_default_and_explicit_split_on_same_endpoint(self) -> None:
        for mode, sizes in (("auto", [35]), ("split16", [16, 16, 3])):
            with self.subTest(mode=mode):
                config = JevMemConfig(jev_base_url="https://api.typesafe.ai/", batch_mode=mode)
                with JevClient(config, api_key="fixture") as client:
                    self.calls.clear()
                    client._evaluate_once = self.client._evaluate_once
                    client.evaluate("traversal", {}, self.questions(35))
                    self.assertEqual([len(call) for call in self.calls], sizes)

    def test_aliyun_worker_defaults_to_two_lanes_and_respects_override(self) -> None:
        endpoint = "https://workspace.cn-beijing.maas.aliyuncs.com/compatible-mode"
        with patch.dict("os.environ", {"TYPESAFE_BASE_URL": endpoint}, clear=True):
            self.assertEqual(JevMemConfig.load().traversal_concurrency, 2)
            self.assertEqual(JevMemConfig.load().traversal_policy, "balanced")
            self.assertEqual(JevMemConfig.load(batch_mode="native").traversal_policy, "legacy")
            with patch.dict("os.environ", {"BOXAGENT_JEV_TRAVERSAL_POLICY": "legacy"}):
                self.assertEqual(JevMemConfig.load().traversal_policy, "legacy")
            with patch.dict("os.environ", {"BOXAGENT_JEV_TRAVERSAL_CONCURRENCY": "1"}):
                self.assertEqual(JevMemConfig.load().traversal_concurrency, 1)

    def test_large_batches_are_split_at_the_provider_limit(self):
        result = self.client.evaluate("relations", {"x": 1}, self.questions(40))
        self.assertEqual([len(call) for call in self.calls], [16, 16, 8])
        self.assertEqual(set(result.values), {f"q{i}" for i in range(40)})
        self.assertEqual(result.usage["input_tokens"], 30)

    def test_traversal_keeps_completed_chunks_only_at_its_resource_limit(self) -> None:
        first = self.client._evaluate_once
        for operation, error, partial in (
            ("traversal", JevBudgetExhausted("deadline"), True),
            ("traversal", JevUnavailable("invalid_response"), False),
            ("relations", JevBudgetExhausted("deadline"), False),
        ):
            with self.subTest(operation=operation, error=type(error).__name__):
                expected = self.questions(16)
                completed = first(operation, {}, expected)
                self.client._evaluate_once = Mock(side_effect=[completed, error])
                if partial:
                    result = self.client.evaluate(operation, {}, self.questions(32))
                    self.assertEqual(set(result.values), set(expected))
                else:
                    with self.assertRaises(type(error)):
                        self.client.evaluate(operation, {}, self.questions(32))

    def test_deadline_does_not_turn_a_validation_failure_into_a_budget_stop(self) -> None:
        client = JevClient(JevMemConfig(fallback_to_magma=False))
        expired = CallBudget(maximum_calls=16, deadline=0)
        with self.assertRaises(JevBudgetExhausted):
            client._failure("traversal", "TypeSafeAPITimeoutError", expired)
        with self.assertRaises(JevUnavailable) as invalid:
            client._failure("traversal", "invalid_response", expired)
        self.assertNotIsInstance(invalid.exception, JevBudgetExhausted)

    def test_small_batches_use_one_request(self):
        self.client.evaluate("observation", {"x": 1}, self.questions(9))
        self.assertEqual(len(self.calls), 1)

    def test_ark_native_batch_uses_beta_header_and_works_with_typed_answers(self) -> None:
        import httpx2

        model = "doubao-seed-2-1-lite-260915"
        state = {"query": "Is the lamp blue?"}
        requests = []

        def reply(request: httpx2.Request) -> httpx2.Response:
            body = json.loads(request.content)
            self.assertEqual(str(request.url), "https://ark.cn-beijing.volces.com/api/v1/systemone")
            self.assertEqual(request.headers["ark-beta-systemone-api"], "true")
            self.assertEqual(request.headers["Authorization"], "Bearer fixture")
            self.assertEqual(body["model"], model)
            self.assertEqual(body["state"], state)
            requests.append(len(body["questions"]))
            answers = {
                k: {"type": "noul", "noul": 0.8}
                for k in reversed(body["questions"]) if k != "colour"
            }
            answers["colour"] = {"type": "choice", "choice": "blue", "confidence": 0.9,
                                 "probabilities": {"blue": 0.9, "red": 0.1}}
            return httpx2.Response(200, json={"model": model, "answers": answers,
                                             "usage": {"input_tokens": 200, "output_tokens": 0}})

        config = JevMemConfig(jev_base_url="https://ark.cn-beijing.volces.com/api",
                              jev_model=model, fallback_to_magma=False, max_retries=0)
        questions = self.questions(32)
        questions["colour"] = Choice(
            instructions="Colour?", criteria={"blue": "Blue", "red": "Red"})
        with JevClient(config, api_key="fixture", transport=httpx2.MockTransport(reply)) as client:
            result = client.evaluate("traversal", state, questions)
        self.assertEqual(requests, [33])
        self.assertEqual(result.values["q31"], .8)
        self.assertEqual(result.choices["colour"].choice, "blue")
        self.assertEqual(result.usage["output_tokens"], 0)

    def test_parallel_traversal_reaches_configured_width_and_preserves_later_success(self) -> None:
        for width in (2, 4):
            with self.subTest(width=width):
                self.client.config = replace(self.client.config, traversal_concurrency=width)
                ready = Barrier(width, timeout=3)

                def score(
                    operation: str, state: object, questions: dict[str, Noul],
                    *, barrier: Barrier = ready, **kwargs: object,
                ) -> ProbabilityResult:
                    barrier.wait()
                    if "q0" in questions:
                        raise JevBudgetExhausted("deadline")
                    return ProbabilityResult(dict.fromkeys(questions, .8), "jev",
                                             usage={"input_tokens": 5})

                self.client._evaluate_once = score
                result = self.client.evaluate("traversal", {}, self.questions(16 * width))
                self.assertEqual(list(result.values), [f"q{i}" for i in range(16, 16 * width)])
                self.assertEqual(result.usage, {"input_tokens": 5 * (width - 1)})

    def test_parallel_relations_matches_serial_chunks(self) -> None:
        questions = self.questions(34)
        results: list[ProbabilityResult] = []
        for width in (1, 2):
            ready = Barrier(width, timeout=3)

            def score(
                _operation: str, _state: object, part: dict[str, Noul],
                *, barrier: Barrier = ready, **_kwargs: object,
            ) -> ProbabilityResult:
                if len(part) == 16:
                    barrier.wait()
                values = {key: int(key[1:]) / 50 for key in part}
                return ProbabilityResult(values, "jev", usage={"input_tokens": len(part)})

            config = replace(self.client.config, batch_mode="split16", traversal_concurrency=width)
            with (
                JevClient(config, api_key="fixture") as client,
                patch.object(client, "_evaluate_once", side_effect=score) as calls,
            ):
                result = client.evaluate("relations", {"context": "fixture"}, questions)
            self.assertCountEqual([len(call.args[2]) for call in calls.call_args_list], [16, 16, 2])
            assert result is not None
            self.assertEqual(list(result.values), list(questions))
            self.assertEqual(result.usage, {"input_tokens": 34})
            results.append(result)
        self.assertEqual(results[0], results[1])

    def test_memory_type_cache_reuses_validated_probabilities_only_for_its_contract(self) -> None:
        config = JevMemConfig(fallback_to_magma=False, max_retries=0, cache_size=0)
        state = {"observation": "Ada likes pottery."}
        questions = self.questions(1)
        cache = Mock(spec=MemoryTypeCache)
        cache.lookup.return_value = None
        cache.publish.return_value = {"q0": .75}
        remote = Mock()
        remote.system_one.return_value.model_dump.return_value = {
            "answers": {"q0": {"type": "noul", "noul": .5}},
            "usage": {"input_tokens": 12},
        }

        with (
            JevClient(config, api_key="fixture") as first,
            JevClient(config, api_key="fixture") as second,
            patch.object(first, "_get_sdk", return_value=remote),
            patch.object(second, "_get_sdk", return_value=remote),
        ):
            self.assertIsNone(first.memory_type_cache)
            first.memory_type_cache = second.memory_type_cache = cache
            outcome = first.evaluate("memory_type", state, questions)
            key = cache.lookup.call_args.args
            self.assertEqual(key[0], config.jev_model)
            canonical = b'{"observation":"Ada likes pottery."}'
            self.assertEqual(key[1], hashlib.sha256(canonical).hexdigest())
            cache.publish.assert_called_once_with(*key, {"q0": .5})
            assert outcome is not None
            self.assertEqual(outcome.values, {"q0": .75})

            cache.lookup.return_value = {"q0": .75}
            cached = second.evaluate("memory_type", state, questions)
            cache.lookup.assert_called_with(*key)
            assert cached is not None
            self.assertEqual(cached.values, outcome.values)
            self.assertEqual(cached.source, "cache")
            self.assertEqual(cached.usage, {})
            remote.system_one.assert_called_once()

            relations = second.evaluate("relations", state, questions)
            assert relations is not None
            self.assertEqual(relations.values, {"q0": .5})
            self.assertEqual(remote.system_one.call_count, 2)
            self.assertEqual(cache.lookup.call_count, 2)
            self.assertEqual(cache.publish.call_count, 1)

            second.evaluate("memory_type", state, {"q0": Noul(instructions="Different contract")})
            changed = cache.lookup.call_args.args
            self.assertEqual(changed[:2], key[:2])
            self.assertNotEqual(changed[2], key[2])

    def test_content_filter_uses_only_the_allowlisted_code_in_failures(self) -> None:
        from httpx2 import Headers

        cases = (
            ({"error": {"code": "DataInspectionFailed", "message": "private body"}}, True),
            ('{"code":"DataInspectionFailed","message":"private body"}', True),
            (" DataInspectionFailed ", True),
            ({"message": "private body mentions DataInspectionFailed"}, False),
            ({"code": "DataInspectionFailed:private body"}, False),
        )
        config = JevMemConfig(fallback_to_magma=False, max_retries=0)
        for body, filtered in cases:
            with self.subTest(filtered=filtered, body=body):
                self.assertIs(content_filter_body(body), filtered)
                reason = "http_400:DataInspectionFailed" if filtered else "http_400"
                audit = Mock()
                remote = Mock()
                remote.system_one.side_effect = TypeSafeAPIError(
                    400, body, Headers(), message="private response",
                )
                with (
                    JevClient(config, api_key="private key", audit=audit) as client,
                    patch.object(client, "_get_sdk", return_value=remote),
                    self.assertRaises(JevUnavailable) as raised,
                ):
                    state = {"observation": "private prompt"}
                    client.evaluate("memory_type", state, self.questions(1))
                self.assertEqual(str(raised.exception), f"memory_type: {reason}")
                audit.emit.assert_called_once_with(
                    "jev_unavailable", operation="memory_type", reason=reason,
                )

    def test_parallel_calls_share_a_hard_budget(self) -> None:
        budget = CallBudget(maximum_calls=5, deadline=monotonic() + 5)

        def consume(_: int) -> int:
            try:
                budget.consume()
            except JevUnavailable:
                return 0
            return 1

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(consume, range(40))), 5)
        self.assertEqual(budget.calls, 5)

    def test_any_failed_chunk_fails_the_batch(self):
        def fail_second(operation, state, questions, **_):
            self.calls.append(list(questions))
            return None if len(self.calls) == 2 else ProbabilityResult(
                {name: 0.5 for name in questions}, "jev")

        self.client._evaluate_once = fail_second
        self.assertIsNone(self.client.evaluate("relations", {"x": 1}, self.questions(40)))
        self.assertEqual(len(self.calls), 2)


@unittest.skipIf(JevClient is None, "需要 Jev-Mem 解释器")
class TemporalOrderTests(unittest.TestCase):
    def test_untimed_naive_and_aware_nodes_sort_together(self):
        class Node:
            def __init__(self, timestamp):
                self.timestamp = timestamp

        nodes = [Node(datetime(2026, 10, 7, tzinfo=UTC)), Node(None),
                 Node(datetime(2026, 10, 6))]
        ordered = sorted(nodes, key=_time_key)
        self.assertIsNone(ordered[0].timestamp)
        self.assertEqual(ordered[1].timestamp, datetime(2026, 10, 6))


@unittest.skipIf(JevClient is None, "需要 Jev-Mem 解释器")
class AutomaticAdmissionTests(unittest.TestCase):
    def setUp(self) -> None:
        # Real build control flow; no local encoder/model or cloud calls.
        self.builder = object.__new__(MemoryBuilder)
        self.builder.jev_config = JevMemConfig(write_enabled=True, admission_enabled=True)
        self.builder.jev = Mock()
        self.builder.trg = Mock()
        self.builder.trg.graph_db.nodes = {}
        self.builder.write_policy = Mock()
        self.builder._build_magma = Mock()
        self.metadata = {"source": "automatic", "source_event_id": "evt-fixture"}

    def test_admission_outage_never_falls_back_to_unchecked_storage(self) -> None:
        self.builder.write_policy.assess_observation.return_value = None
        with self.assertRaises(MemoryAdmissionUnavailable):
            self.builder.build("我喜欢爵士乐", metadata=self.metadata)
        self.builder._build_magma.assert_not_called()
        self.builder.trg.vector_db.add_vector.assert_not_called()
        self.builder.trg.graph_db.add_node.assert_not_called()
        self.builder.jev.audit.emit.assert_called_with(
            "memory_admission_unavailable", source_event_id="evt-fixture")

    def test_filler_is_rejected_by_the_decision_model(self) -> None:
        self.builder.write_policy.assess_observation.return_value = (
            MemoryAdmission(.01, .1, .1, .1, 0), MemoryTypeScores(.1, .1, .1, .1))
        for text in ("？", "可以", "好的！", "OK"):
            self.assertIsNone(self.builder.build(text, metadata=self.metadata))
        self.assertEqual(self.builder.write_policy.assess_observation.call_count, 4)
        self.builder._build_magma.assert_not_called()

    def test_provider_rejection_stays_rejected(self) -> None:
        self.builder.write_policy.assess_observation.return_value = (
            MemoryAdmission(.01, .1, .1, .1, 0), MemoryTypeScores(.1, .1, .1, .1))
        self.assertIsNone(self.builder.build("我在等这次回复", metadata=self.metadata))
        self.builder._build_magma.assert_not_called()

    def test_clear_recallable_fact_is_not_vetoed_by_low_importance(self) -> None:
        self._prepare_admitted_write()
        self.builder.write_policy.assess_observation.return_value = (
            MemoryAdmission(.45, .50, .10, .95, .05, recallable_evidence=.92),
            MemoryTypeScores(.10, .90, .10, .10),
        )
        self.builder.write_policy.relations.return_value = []
        node = self.builder.build("我家的猫叫糯米", metadata=self.metadata)
        self.assertEqual(node.content_narrative, "我家的猫叫糯米")
        self.builder._store_jev_node.assert_called_once_with(node, [])

    def test_duplicate_or_transient_turn_is_rejected_despite_other_positive_signals(self) -> None:
        memory_type = MemoryTypeScores(.1, .8, .1, .9)
        for admission in (
            MemoryAdmission(.95, .9, .9, .9, .92, recallable_evidence=.95),
            MemoryAdmission(.95, .9, .9, .9, .05, recallable_evidence=.95, current_only=.95),
        ):
            self.builder.write_policy.assess_observation.return_value = (admission, memory_type)
            self.assertIsNone(self.builder.build("Good, that's enough", metadata=self.metadata))
        self.builder.trg.graph_db.add_node.assert_not_called()

    def test_explicit_write_requires_a_successful_type_decision(self) -> None:
        self.builder.write_policy.memory_type.return_value = None
        with self.assertRaises(MemoryWriteUnavailable):
            self.builder.build("项目名称是 OK", metadata={**self.metadata, "explicit": True})
        self.builder.write_policy.assess_observation.assert_not_called()
        self.builder._build_magma.assert_not_called()
        self.builder.trg.vector_db.add_vector.assert_not_called()
        self.builder.trg.graph_db.add_node.assert_not_called()

    def _prepare_admitted_write(self) -> None:
        self.builder.write_policy.assess_observation.return_value = (
            MemoryAdmission(.95, .9, .9, .9, 0), MemoryTypeScores(.1, .8, .1, .9))
        self.builder.temporal_parser = Mock()
        self.builder.temporal_parser.describe_references.return_value = []
        self.builder.trg.keyword_enricher.extract_keywords.return_value = ["爵士"]
        self.builder.trg.keyword_enricher.enrich_content.return_value = "我喜欢爵士乐"
        self.builder.trg.encoder.encode.return_value = [1., 0.]
        self.builder.trg.vector_db.search.return_value = []
        self.builder._jev_writes = 0
        self.builder.index_event = Mock()
        self.builder._store_jev_node = Mock(return_value=0)

    def test_relation_outage_inserts_neither_graph_nor_vector(self) -> None:
        self._prepare_admitted_write()
        self.builder.write_policy.relations.return_value = None
        with self.assertRaises(MemoryWriteUnavailable):
            self.builder.build("我喜欢爵士乐", metadata=self.metadata)
        self.builder._store_jev_node.assert_not_called()
        self.builder._build_magma.assert_not_called()
        self.builder.trg.vector_db.add_vector.assert_not_called()
        self.builder.trg.graph_db.add_node.assert_not_called()

    def test_successful_decisions_continue_to_canonical_insertion(self) -> None:
        self._prepare_admitted_write()
        self.builder.write_policy.relations.return_value = []
        node = self.builder.build("我喜欢爵士乐", metadata=self.metadata)
        self.assertEqual(node.content_narrative, "我喜欢爵士乐")
        self.builder._store_jev_node.assert_called_once_with(node, [])
        self.builder._build_magma.assert_not_called()

    def test_periodic_decision_failure_rolls_back_new_observation(self) -> None:
        self._prepare_admitted_write()
        del self.builder._store_jev_node
        self.builder.jev_config = JevMemConfig(write_enabled=True, consolidation_interval=20)
        self.builder._consolidating = False
        self.builder._jev_writes = 19
        self.builder.write_policy.memory_type.return_value = MemoryTypeScores(.1, .8, .1, .9)
        self.builder.write_policy.relations.return_value = []
        self.builder.create_temporal_links = Mock(return_value=0)
        self.builder.create_temporal_proximity_links = Mock(return_value=0)
        self.builder.consolidate = Mock(side_effect=JevUnavailable("timeout"))
        with self.assertRaises(JevUnavailable):
            self.builder.build("我喜欢爵士乐", metadata=self.metadata)
        node_id = self.builder.consolidate.call_args.args[0]
        self.builder.trg.graph_db.delete_node.assert_called_once_with(node_id)
        self.builder.trg.vector_db.delete_vector.assert_called_once_with(node_id)
        self.builder.index_event.assert_not_called()
        self.assertEqual(self.builder._jev_writes, 19)

    def test_strict_client_propagates_failure_instead_of_mock_decisions(self) -> None:
        client = JevClient(JevMemConfig(fallback_to_magma=False, max_retries=0), api_key="")
        with self.assertRaises(JevUnavailable):
            client.evaluate("observation", {"observation": "我喜欢猫"},
                            {"should_store": Noul(instructions="Should this be stored?")},
                            mock_values={"should_store": .95})

    def test_production_worker_requires_strict_decisions(self) -> None:
        from pathlib import Path

        from boxagent.infrastructure.memory.jev_mem.worker import Worker
        endpoint = "https://workspace.cn-beijing.maas.aliyuncs.com/compatible-mode"
        with (
            patch.dict("os.environ", {"TYPESAFE_API_KEY": "fixture", "TYPESAFE_BASE_URL": endpoint},
                       clear=True),
            patch("boxagent.infrastructure.memory.jev_mem.api.JevMemSystem") as system,
            patch("boxagent.infrastructure.memory.jev_mem.core.query_engine.QueryEngine") as direct,
        ):
            Worker(Path("unused-fixture-cache"), "auto")
        config = system.call_args.kwargs["jev_config"]
        self.assertEqual(config.traversal_policy, "balanced")
        self.assertEqual(direct.call_args.kwargs["jev_config"].traversal_policy, "legacy")
        self.assertTrue(config.write_enabled)
        self.assertFalse(config.admission_enabled)
        self.assertEqual((config.anchor_count, config.total_graph_budget), (30, 80))
        self.assertEqual((config.answer_top_k, config.multihop_top_k), (40, 50))
        self.assertEqual(config.continue_threshold, .15)
        self.assertEqual(config.consolidation_interval, 20)
        self.assertFalse(config.jev_mock)
        self.assertFalse(config.fallback_to_magma)

    def test_worker_query_attaches_activation_without_mutating_trace_or_audit(self) -> None:
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace

        from boxagent.infrastructure.memory.jev_mem.core.graph_db import EventNode
        from boxagent.infrastructure.memory.jev_mem.worker import Worker

        with tempfile.TemporaryDirectory() as directory:
            cache_dir = Path(directory)
            audit_path = cache_dir / "decisions.jsonl"
            published = EventNode(
                node_id="n1",
                content_narrative="用户喜欢听爵士乐",
                attributes={"source": "chat", "session_id": "s1", "dia_id": "D1:1",
                            "speaker": "user", "original_text": "我喜欢爵士乐"},
            )
            fake_context = SimpleNamespace(
                anchor_nodes=[published],
                metadata={
                    "controller": "jev-mem",
                    "mode": "deep",
                    "_activation": {
                        "seed_ids": ["n1"],
                        "visited_order": ["n1"],
                        "graph_selected_ids": ["n1"],
                        "scores": {"n1": 0.91},
                        "paths": {"n1": ["n1"]},
                        "traversed_edges": [],
                        "top_k": 5,
                        "graph_node_count": 1,
                        "graph_edge_count": 0,
                    },
                },
            )
            with (
                patch.dict("os.environ", {"TYPESAFE_API_KEY": "fixture"}, clear=True),
                patch("boxagent.infrastructure.memory.jev_mem.api.JevMemSystem") as system_cls,
                patch("boxagent.infrastructure.memory.jev_mem.core.query_engine.QueryEngine"),
            ):
                system = system_cls.return_value
                system.graph_db.nodes = {"n1": published}
                system.graph_db.links = {}
                system.memory_builder.jev_config = JevMemConfig(answer_top_k=5)
                system.query_engine.query.return_value = (fake_context, "我喜欢爵士乐")
                worker = Worker(cache_dir, "auto")
                result = worker.handle(
                    {"operation": "query", "question": "喜欢什么音乐", "mode": "deep"}
                )

            self.assertNotIn("_activation", result["trace"])
            self.assertIn("activation", result)
            self.assertEqual(result["activation"]["seed_ids"], ["n1"])
            self.assertEqual(result["activation"]["traversed_edges"], [])
            self.assertEqual(result["activation"]["nodes"][0]["content"], "我喜欢爵士乐")
            self.assertEqual(result["activation"]["nodes"][0]["dia_id"], "D1:1")
            self.assertFalse(audit_path.exists())


if __name__ == "__main__":
    unittest.main()
