"""Validated, opt-in configuration for the Jev-Mem control plane."""

import json
import math
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class JevMemConfig:
    write_enabled: bool = False
    read_enabled: bool = False
    admission_enabled: bool = False
    jev_mock: bool = False
    decision_backend: str = "jev"
    laya_model: str = "convaiinnovations/laya"
    laya_subfolder: str = ""
    laya_device: str = "auto"
    laya_batch_size: int = 8
    jev_model: str = "jev-latest"
    decision_schema_version: str = "noul-choice-v3-magma-temporal"
    retrieval_schema_version: str = "anchored-temporal-v1"
    jev_base_url: str = "https://api.typesafe.ai"
    timeout_seconds: float = 3.0
    max_retries: int = 2
    cache_size: int = 1024
    fallback_to_magma: bool = True
    admission_threshold: float = 0.60
    relation_threshold: float = 0.60
    candidate_top_k: int = 10
    admission_weights: tuple[float, float, float, float] = (0.4, 0.3, 0.3, 0.2)
    total_graph_budget: int = 20
    probability_exponent: float = 1.5
    minimum_graph_budget: int = 1
    graph_activation_threshold: float = 0.15
    anchor_count: int = 5
    answer_top_k: int = 15
    multihop_top_k: int = 30
    beam_width: int = 5
    maximum_depth: int = 5
    maximum_nodes: int = 30
    maximum_edges: int = 200
    traversal_policy: str = "legacy"
    second_hop_jev_candidates: int = 0
    batch_mode: str = "auto"
    traversal_concurrency: int = 1
    maximum_jev_calls: int = 10
    max_latency_seconds: float = 15.0
    transition_weights: tuple[float, float, float, float, float] = (0.25, 0.35, 0.15, 0.15, 0.10)
    stopping_enabled: bool = True
    evidence_sufficient_threshold: float = 0.85
    continue_threshold: float = 0.40
    consolidation_interval: int = 0
    consolidation_threshold: float = 0.85
    audit_path: str = ""
    entity_hub_damping: bool = False
    session_diversity_enabled: bool = False
    speaker_aware_entity_gating: bool = True
    max_entity_links_per_node: int = 0
    use_claims_and_cards: bool = False

    def __post_init__(self) -> None:
        if self.decision_backend not in ("jev", "laya", "laya-mlx"):
            raise ValueError("decision_backend must be jev, laya or laya-mlx")
        for name in ("laya_model", "laya_device"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(name + " must be a nonempty string")
        if not isinstance(self.laya_subfolder, str):
            raise ValueError("laya_subfolder must be a string")
        if self.decision_backend == "laya-mlx" and self.laya_device not in ("auto", "cpu", "gpu", "metal"):
            raise ValueError("laya-mlx device must be auto, cpu, gpu or metal")
        self._integer("laya_batch_size", 1)
        self._integer("second_hop_jev_candidates", 0)
        if self.second_hop_jev_candidates > 4:
            raise ValueError("second_hop_jev_candidates must be between 0 and 4")
        if self.traversal_policy not in ("legacy", "unique", "reserved", "balanced"):
            raise ValueError("traversal_policy must be legacy, unique, reserved or balanced")
        if self.batch_mode not in ("auto", "native", "split16"):
            raise ValueError("batch_mode must be auto, native or split16")
        if type(self.traversal_concurrency) is not int or self.traversal_concurrency not in (1, 2, 4):
            raise ValueError("traversal_concurrency must be 1, 2 or 4")
        for name in ("admission_threshold", "relation_threshold", "graph_activation_threshold",
                     "evidence_sufficient_threshold", "continue_threshold", "consolidation_threshold"):
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError(name + " must be in [0, 1]")
        for name in ("candidate_top_k", "anchor_count", "answer_top_k", "multihop_top_k", "beam_width", "maximum_nodes", "maximum_edges"):
            self._integer(name, 1)
        for name in ("max_retries", "cache_size", "total_graph_budget", "minimum_graph_budget",
                     "maximum_depth", "maximum_jev_calls", "consolidation_interval",
                     "max_entity_links_per_node"):
            self._integer(name, 0)
        for name in ("timeout_seconds", "max_latency_seconds", "probability_exponent"):
            if not math.isfinite(getattr(self, name)) or getattr(self, name) <= 0:
                raise ValueError(name + " must be positive and finite")
        for name, count in (("admission_weights", 4), ("transition_weights", 5)):
            weights = getattr(self, name)
            if len(weights) != count or any(not math.isfinite(w) or w < 0 for w in weights) or not sum(weights):
                raise ValueError("Invalid " + name)
        if sum(self.admission_weights[:3]) <= 0:
            raise ValueError("At least one positive admission utility weight is required")
        for name in ("write_enabled", "read_enabled", "admission_enabled", "jev_mock", "fallback_to_magma", "stopping_enabled",
                     "entity_hub_damping", "session_diversity_enabled", "speaker_aware_entity_gating",
                     "use_claims_and_cards"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(name + " must be a boolean")

    def _integer(self, name: str, minimum: int) -> None:
        value = getattr(self, name)
        if type(value) is not int or value < minimum:
            raise ValueError(name + " must be an integer >= " + str(minimum))

    @classmethod
    def load(cls, path: str | Path | None = None, **overrides: object) -> "JevMemConfig":
        values = json.loads(Path(path).read_text()) if path else {}
        allowed = {f.name for f in fields(cls)}
        if set(values) - allowed:
            raise ValueError("Unknown Jev-Mem settings: " + str(sorted(set(values) - allowed)))
        for env, setting in (("TYPESAFE_DEFAULT_MODEL", "jev_model"), ("TYPESAFE_BASE_URL", "jev_base_url"),
                             ("BOXAGENT_JEV_BATCH_MODE", "batch_mode"),
                             ("BOXAGENT_JEV_TRAVERSAL_POLICY", "traversal_policy")):
            if os.getenv(env):
                values[setting] = os.environ[env]
        for env, setting in (
            ("BOXAGENT_JEV_TRAVERSAL_CONCURRENCY", "traversal_concurrency"),
            ("BOXAGENT_JEV_MAX_ENTITY_LINKS", "max_entity_links_per_node"),
        ):
            if raw := os.getenv(env):
                values[setting] = int(raw)
        for env, setting in (
            ("BOXAGENT_JEV_ENTITY_HUB_DAMPING", "entity_hub_damping"),
            ("BOXAGENT_JEV_SESSION_DIVERSITY", "session_diversity_enabled"),
            ("BOXAGENT_JEV_SPEAKER_AWARE_GATING", "speaker_aware_entity_gating"),
            ("BOXAGENT_JEV_USE_CLAIMS_CARDS", "use_claims_and_cards"),
        ):
            raw = os.getenv(env)
            if raw is not None:
                value = raw.strip().lower()
                if value not in {"1", "0", "true", "false"}:
                    raise ValueError(f"{env} must be 1, 0, true, or false")
                values[setting] = value in {"1", "true"}
        values.update({k: v for k, v in overrides.items() if v is not None})
        host = urlsplit(values.get("jev_base_url", cls.jev_base_url)).hostname or ""
        if host.endswith(".maas.aliyuncs.com"):
            values.setdefault("traversal_concurrency", 2)
            if values.get("decision_backend", "jev") == "jev" and values.get("batch_mode", "auto") != "native":
                values.setdefault("traversal_policy", "balanced")
        return cls(**values)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)
