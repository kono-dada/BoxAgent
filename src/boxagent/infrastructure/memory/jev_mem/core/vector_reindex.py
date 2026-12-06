"""Rebuild a stored graph's vector views without rewriting its evidence or links."""

import json
from collections.abc import Mapping, Sequence
from itertools import batched
from pathlib import Path

import numpy as np

from .graph_db import EpisodeNode, EventNode, NetworkXGraphDB, SessionNode
from .keyword_enrichment import KeywordEnricher
from .memory_transaction import publish_memory_artifacts
from .vector_db import FAISSVectorDB, NumpyVectorDB, VectorEncoder, create_vector_db

type MemoryNode = EventNode | EpisodeNode | SessionNode

_BATCH_SIZE = 32


def _text(node: MemoryNode) -> str:
    for value in (
        node.attributes.get("raw_content"), node.attributes.get("original_text"),
        getattr(node, "content_narrative", None), getattr(node, "summary", None),
        getattr(node, "title", None),
    ):
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _write_graph_vectors(source: Path, destination: Path,
                         vectors: Mapping[str, list[float]]) -> None:
    # Copy only the embedding field from the new index. Preserve even legacy
    # attributes or additional fields that the current graph loader translates.
    graph = json.loads(source.read_text(encoding="utf-8"))
    rows = graph["nodes"]
    if len(rows) != len(vectors) or {row["node_id"] for row in rows} != vectors.keys():
        raise ValueError("Graph source IDs changed during vector rebuild")
    for row in rows:
        row["embedding_vector"] = vectors[row["node_id"]]
    with destination.open("w", encoding="utf-8") as stream:
        json.dump(graph, stream, ensure_ascii=False, indent=2)


def _build_rows(
    nodes: Sequence[MemoryNode], encoder: VectorEncoder, keywords: KeywordEnricher,
    previous: FAISSVectorDB | NumpyVectorDB,
) -> list[tuple[str, np.ndarray, dict[str, object]]]:
    documents = [keywords.enrich_content(_text(node), node.attributes) for node in nodes]
    encode = getattr(encoder, "encode_document", None)
    encoded = np.asarray(
        encode(documents, batch_size=_BATCH_SIZE) if callable(encode)
        else encoder.encode(documents), dtype=np.float32,
    )
    if encoded.shape != (len(nodes), encoder.dimension) or not np.isfinite(encoded).all():
        raise ValueError("Invalid document embeddings during vector rebuild")
    rows = []
    for node, vector in zip(nodes, encoded, strict=True):
        prior = previous.entries.get(node.node_id)
        stamp = (getattr(node, "timestamp", None) or getattr(node, "start_timestamp", None)
                 or getattr(node, "date_time", None))
        metadata: dict[str, object] = {
            "keywords": node.attributes.get("keywords", []),
            "entities": node.attributes.get("entities", []),
        }
        if stamp is not None:
            metadata["timestamp"] = stamp.isoformat() if hasattr(stamp, "isoformat") else stamp
        if prior is not None:
            metadata.update(prior.metadata)
        rows.append((node.node_id, vector, metadata))
    return rows


def load_vector_views(
    cache: Path, graph: NetworkXGraphDB, previous: FAISSVectorDB | NumpyVectorDB,
    encoder: VectorEncoder, keywords: KeywordEnricher,
) -> FAISSVectorDB | NumpyVectorDB:
    """Open the persisted vector views and reconcile them with the active encoder."""
    vector_path = cache / "vectors"
    backend = "faiss" if isinstance(previous, FAISSVectorDB) else "numpy"
    if vector_path.exists():
        backend = "numpy" if vector_path.is_file() else "faiss"

    def empty() -> FAISSVectorDB | NumpyVectorDB:
        vectors = create_vector_db(
            backend, encoder.dimension, embedding_model=encoder.model_identifier,
        )
        vectors.persist_path = str(vector_path)
        return vectors

    persisted = empty()
    if vector_path.exists():
        persisted.load()
        if (persisted.dimension == encoder.dimension and
                persisted.embedding_model == encoder.model_identifier):
            return persisted
    if not graph.nodes:
        return empty()
    if not (cache / "graph.json").is_file():
        raise ValueError("Cannot rebuild an unsaved memory graph")

    fresh = empty()
    replacements: dict[str, list[float]] = {}
    for chunk in batched(graph.nodes.values(), _BATCH_SIZE):
        rows = _build_rows(chunk, encoder, keywords, persisted)
        if fresh.add_vectors(rows) != len(rows):
            raise ValueError("Could not index every memory graph node")
        replacements.update((node_id, vector.tolist()) for node_id, vector, _ in rows)

    def write(stage: Path) -> None:
        fresh.save(str(stage / "vectors"))
        _write_graph_vectors(cache / "graph.json", stage / "graph.json", replacements)

    publish_memory_artifacts(cache, write, swap_vectors=True)
    for node_id, vector in replacements.items():
        graph.update_node(node_id, {"embedding_vector": vector})
    return fresh
