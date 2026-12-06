"""Offline tests for packaged EmbeddingGemma and vector-store upgrades."""

from __future__ import annotations

import builtins
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from boxagent.infrastructure.memory.embedding_model import (
    EMBEDDING_MARKER,
    EMBEDDING_REPO,
    EMBEDDING_REVISION,
)
from boxagent.infrastructure.system import startup_probes


def test_startup_probes_reject_missing_or_incompatible_embedding_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    embedding = tmp_path / "models/embedding"
    embedding.mkdir(parents=True)
    (embedding / "model.safetensors").touch()
    monkeypatch.delenv("BOXAGENT_EMBEDDING_KEEP_MULTIMODAL", raising=False)
    missing = {"state": "missing", "code": "embedding_missing"}
    assert startup_probes.check_component("memory", data=tmp_path, model=tmp_path) == missing
    marker = {"repo_id": EMBEDDING_REPO, "revision": "other", "mode": "text-only",
              "dimension": 768, "format_version": 1}
    (embedding / EMBEDDING_MARKER).write_text(json.dumps(marker), encoding="utf-8")
    assert startup_probes.check_component("memory", data=tmp_path, model=tmp_path) == missing
    marker["revision"] = EMBEDDING_REVISION
    (embedding / EMBEDDING_MARKER).write_text(json.dumps(marker), encoding="utf-8")
    assert startup_probes.check_component("embedding", data=tmp_path, model=tmp_path) == {
        "state": "ready", "code": "",
    }
    monkeypatch.setenv("BOXAGENT_EMBEDDING_KEEP_MULTIMODAL", " TrUe ")
    assert startup_probes.check_component("memory", data=tmp_path, model=tmp_path) == missing


def test_startup_probes_gemma2_prune_and_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    torch = pytest.importorskip("torch")
    safetensors = pytest.importorskip("safetensors")
    torch_io = pytest.importorskip("safetensors.torch")
    hub = pytest.importorskip("huggingface_hub")
    embedding = tmp_path / "models/embedding"
    embedding.mkdir(parents=True)
    (embedding / "model.safetensors").write_bytes(b"legacy")
    (embedding / "legacy").touch()
    abandoned = embedding.parent / ".embedding-stage-interrupted"
    abandoned.mkdir()
    (abandoned / "model.safetensors").touch()
    tensors = {
        "encoder.text.weight": torch.ones(3, dtype=torch.bfloat16),
        "projection.weight": torch.ones(2),
        "vision_tower.layer.weight": torch.ones(1),
        "embed_image.weight": torch.ones(1),
        "audio_tower.layer.weight": torch.ones(1),
    }
    metadata = {"format": "pt", "note": "test"}
    checkpoints: list[Path] = []
    only_modalities = False

    def download(**options: Any) -> None:
        assert options["repo_id"] == EMBEDDING_REPO
        assert options["revision"] == EMBEDDING_REVISION
        assert options["max_workers"] == 2 and "*.jinja" in options["allow_patterns"]
        path = Path(options["local_dir"])
        path.mkdir()
        weights = path / "model.safetensors"
        checkpoints.append(weights)
        subset = {"audio_tower.weight": tensors["audio_tower.layer.weight"]}
        torch_io.save_file(subset if only_modalities else tensors, weights, metadata=metadata)
        for name in ("config.json", "tokenizer.model", "chat_template.jinja", "modules.json",
                     "1_Pooling/config.json", "2_Normalize/config.json"):
            file = path / name
            file.parent.mkdir(exist_ok=True)
            file.write_text("fixture", encoding="utf-8")

    monkeypatch.setattr(hub, "snapshot_download", download)
    monkeypatch.delenv("BOXAGENT_EMBEDDING_KEEP_MULTIMODAL", raising=False)
    ready = {"state": "ready", "code": ""}
    assert startup_probes.check_component("prepare-memory", data=tmp_path, model=tmp_path) == ready
    assert not (embedding / "legacy").exists() and not abandoned.exists()
    receipt = json.loads((embedding / EMBEDDING_MARKER).read_text())
    assert receipt == {
        "repo_id": EMBEDDING_REPO, "revision": EMBEDDING_REVISION, "mode": "text-only",
        "dimension": 768, "format_version": 1,
    }
    with safetensors.safe_open(embedding / "model.safetensors", framework="pt") as file:
        assert set(file.keys()) == {"encoder.text.weight", "projection.weight"}
        assert file.metadata() == metadata
        assert file.get_tensor("encoder.text.weight").dtype == torch.bfloat16
    assert (embedding / "chat_template.jinja").is_file()
    assert (embedding / "2_Normalize/config.json").is_file()
    assert len(checkpoints) == 1 and not checkpoints[0].exists()
    assert startup_probes.check_component("prepare-memory", data=tmp_path, model=tmp_path) == ready
    assert len(checkpoints) == 1

    monkeypatch.setenv("BOXAGENT_EMBEDDING_KEEP_MULTIMODAL", " 1 ")
    assert startup_probes.check_component("memory", data=tmp_path, model=tmp_path)["state"] == (
        "missing"
    )
    assert startup_probes.check_component("prepare-memory", data=tmp_path, model=tmp_path) == ready
    assert json.loads((embedding / EMBEDDING_MARKER).read_text())["mode"] == "full"
    with safetensors.safe_open(embedding / "model.safetensors", framework="pt") as file:
        assert set(file.keys()) == set(tensors)
        assert file.metadata() == metadata

    for value in ("1", "0"):
        monkeypatch.setenv("BOXAGENT_EMBEDDING_KEEP_MULTIMODAL", value)
        assert startup_probes.check_component("prepare-memory", data=tmp_path, model=tmp_path) == (
            ready
        )
    assert len(checkpoints) == 2
    assert all(not item.exists() for item in checkpoints)
    assert not list(embedding.parent.glob(".embedding-*"))

    only_modalities = True
    (embedding / EMBEDDING_MARKER).write_text('{"mode": "old"}', encoding="utf-8")
    before = (embedding / "model.safetensors").read_bytes()
    with pytest.raises(ValueError, match="no text tensors"):
        startup_probes.check_component("prepare-memory", data=tmp_path, model=tmp_path)
    assert (embedding / "model.safetensors").read_bytes() == before
    assert (embedding / EMBEDDING_MARKER).read_text() == '{"mode": "old"}'
    assert not list(embedding.parent.glob(".embedding-*"))


def test_vector_encoder_gemma2_asymmetric_and_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    np = pytest.importorskip("numpy")
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    from boxagent.infrastructure.memory.jev_mem.core.vector_db import VectorEncoder

    config = SimpleNamespace(vision_config=object(), audio_config=object(),
                             text_config=SimpleNamespace(embedding_dim=768))
    calls: list[list[str]] = []

    class Model:
        def to(self, device: str) -> Model:
            assert device == "cpu"
            return self

        def eval(self) -> Model:
            return self

        def __call__(self, *, input_ids: Any, attention_mask: Any) -> SimpleNamespace:
            assert torch.is_inference_mode_enabled()
            assert attention_mask.shape == input_ids.shape
            hidden = torch.zeros(len(input_ids), 3, 768, dtype=torch.float32)
            hidden[:, 0, 0] = 2
            hidden[:, 1, 1] = 4
            hidden[:, 2] = 100  # Padding must not contribute to the pooled vector.
            return SimpleNamespace(last_hidden_state=hidden)

    def tokenizer(texts: list[str], **options: Any) -> dict[str, Any]:
        calls.append(texts)
        assert options == {
            "padding": True, "truncation": True, "max_length": 8192, "return_tensors": "pt",
        }
        return {"input_ids": torch.tensor([[1, 2, 0]] * len(texts)),
                "attention_mask": torch.tensor([[1, 1, 0]] * len(texts))}

    def model_loader(name: str, **options: Any) -> Model:
        assert options["config"].vision_config is None and options["config"].audio_config is None
        assert options["dtype"] is torch.float32
        assert name == str(tmp_path) or options["revision"] == EMBEDDING_REVISION
        return Model()

    original_import = builtins.__import__

    def forbid_torchvision(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.split(".")[0] == "torchvision":
            pytest.fail("The text-only encoder imported torchvision")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(transformers, "AutoConfig", SimpleNamespace(
        from_pretrained=Mock(return_value=config),
    ))
    monkeypatch.setattr(transformers, "AutoTokenizer", SimpleNamespace(
        from_pretrained=Mock(return_value=tokenizer),
    ))
    monkeypatch.setattr(transformers, "AutoModel", SimpleNamespace(from_pretrained=model_loader))
    monkeypatch.setattr(builtins, "__import__", forbid_torchvision)
    (tmp_path / "config.json").write_text('{"model_type": "embedding_gemma2"}')
    monkeypatch.setenv("BOXAGENT_EMBEDDING_MODEL", str(tmp_path))

    from boxagent.infrastructure.memory.jev_mem.core import vector_db

    monkeypatch.setattr(vector_db, "local_model_device", lambda: "cpu")
    encoder = VectorEncoder("all-MiniLM-L6-v2", use_openai=False)
    assert encoder.model_identifier == f"{EMBEDDING_REPO}:768"
    assert calls == [["warmup"]]
    query = encoder.encode_query("café")
    assert calls[-1] == ["task: search result | query: café"] and query.shape == (1, 768)
    np.testing.assert_allclose(query[0, :2], np.array([1, 2]) / np.sqrt(5))
    np.testing.assert_allclose(np.linalg.norm(query), 1)
    query[:] = 10
    assert encoder.encode_query(" cafe\u0301 ")[0, 0] < 1 and len(calls) == 2
    assert encoder.encode_document(["tea", "rice"], batch_size=1).shape == (2, 768)
    assert calls[-2:] == [["title: none | text: tea"], ["title: none | text: rice"]]
    encoder.encode("beans")
    assert calls[-1] == ["title: none | text: beans"]
    for index in range(256):
        encoder.encode_query(str(index))
    count = len(calls)
    encoder.encode_query("0")
    encoder.encode_query("255")
    assert len(calls) == count and len(encoder._query_cache) == 256
    encoder.encode_query("café")
    assert len(calls) == count + 1 and len(encoder._query_cache) == 256
    assert VectorEncoder("embeddinggemma-2", use_openai=False).model_identifier == (
        encoder.model_identifier
    )


def test_vector_db_lossless_reindex_on_model_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    np = pytest.importorskip("numpy")
    pytest.importorskip("faiss")
    from boxagent.infrastructure.memory.jev_mem.core import memory_transaction, trg_memory
    from boxagent.infrastructure.memory.jev_mem.core.claim_store import ClaimCardStore
    from boxagent.infrastructure.memory.jev_mem.core.graph_db import (
        EventNode,
        Link,
        LinkType,
        NetworkXGraphDB,
        NodeType,
    )
    from boxagent.infrastructure.memory.jev_mem.core.vector_db import FAISSVectorDB
    from boxagent.infrastructure.memory.jev_mem.worker import Worker

    graph = NetworkXGraphDB()
    stamp = datetime(2026, 12, 6, tzinfo=UTC)
    for key, kind, text in (("turn", NodeType.EVENT, "I enjoy pottery"),
                            ("story", NodeType.NARRATIVE, "Pottery at the studio")):
        graph.add_node(EventNode(node_id=key, node_type=kind, timestamp=stamp,
                                 content_narrative=text, embedding_vector=[1.] * 384,
                                 attributes={"session_id": "first", "entities": ["pottery"]}))
    graph.add_link(Link(source_node_id="turn", target_node_id="story", link_type=LinkType.ENTITY))
    graph_file = tmp_path / "graph.json"
    graph.save(str(graph_file))
    original = json.loads(graph_file.read_text())
    original["nodes"][0]["legacy_extra"] = {"preserve": True}
    original["nodes"][0]["attributes"]["raw_content"] = "I enjoy pottery at home."
    graph_file.write_text(json.dumps(original))
    claims = ClaimCardStore(tmp_path / "claims_cards.json")
    claims.upsert_claim(subject="user", predicate="hobby", value="pottery", source_ids=["turn"])
    claims.upsert_topic_card(scope="default", session_id="first", topic="craft", person="user",
                             source_ids=["turn"], summary="Pottery.")
    claim_bytes = claims.path.read_bytes()

    vector_path = tmp_path / "vectors"
    old = FAISSVectorDB(384)
    for key in graph.nodes:
        assert old.add_vector(key, np.ones(384, dtype=np.float32), {"custom": key})
    old.save(str(vector_path))
    metadata_file = vector_path / "metadata.json"
    legacy = json.loads(metadata_file.read_text())
    del legacy["embedding_model"]
    metadata_file.write_text(json.dumps(legacy))
    documents: list[str] = []

    class Encoder:
        dimension = 768
        model_identifier = f"{EMBEDDING_REPO}:768"

        def encode_document(self, texts: str | list[str], *, batch_size: int = 32) -> Any:
            assert batch_size == 32
            rows = [texts] if isinstance(texts, str) else texts
            documents.extend(rows)
            return np.eye(1, self.dimension, dtype=np.float32).repeat(len(rows), axis=0)

        def encode(self, texts: str | list[str]) -> Any:
            return self.encode_document(texts)

        def encode_query(self, _query: str) -> Any:
            return np.eye(1, self.dimension, dtype=np.float32)

    monkeypatch.setattr(trg_memory, "VectorEncoder", Mock(return_value=Encoder()))
    swap = memory_transaction.install_directory

    def fail_swap(_prepared: Path, _target: Path) -> None:
        raise OSError("fixture stops during the atomic vector swap")

    monkeypatch.setattr(memory_transaction, "install_directory", fail_swap)
    with pytest.raises(memory_transaction.PendingMemoryCommit):
        Worker(tmp_path, "mock")
    assert json.loads(graph_file.read_text()) == original
    assert json.loads(metadata_file.read_text()) == legacy
    assert claims.path.read_bytes() == claim_bytes

    monkeypatch.setattr(memory_transaction, "install_directory", swap)
    worker = Worker(tmp_path, "mock")
    assert len(documents) == 2 and documents[0].startswith("I enjoy pottery at home.")
    assert claims.path.read_bytes() == claim_bytes
    migrated = json.loads(graph_file.read_text())
    for row, old_row in zip(migrated["nodes"], original["nodes"], strict=True):
        assert row["embedding_vector"] == [1., *[0.] * 767]
        assert {**row, "embedding_vector": old_row["embedding_vector"]} == old_row
    assert migrated["links"] == original["links"]
    assert not (tmp_path / ".session-memory-pending").exists()
    metadata = json.loads(metadata_file.read_text())
    assert metadata["dimension"] == 768 and metadata["embedding_model"] == f"{EMBEDDING_REPO}:768"
    assert set(metadata["entries"]) == set(graph.nodes) == set(worker.system.graph_db.nodes)
    assert metadata["entries"]["turn"]["metadata"]["custom"] == "turn"
    assert metadata["entries"]["turn"]["metadata"]["timestamp"] == stamp.isoformat()
    assert worker.system.vector_db is worker.system.trg_memory.vector_db
    response = worker.handle({"operation": "query", "question": "pottery", "mode": "direct"})
    assert response["memories"]
    Worker(tmp_path, "mock")
    assert len(documents) == 2


def test_explicit_same_turn_rewrites_index_and_vector_and_preserves_original_asr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    np = pytest.importorskip("numpy")
    from boxagent.infrastructure.memory.jev_mem.core import trg_memory
    from boxagent.infrastructure.memory.jev_mem.core.graph_db import EventNode
    from boxagent.infrastructure.memory.jev_mem.worker import Worker

    class Encoder:
        dimension = 4
        model_identifier = "fixture:4"

        def encode_document(self, text: str) -> Any:
            assert "锡林河" in text
            return np.asarray([[0., 1., 0., 0.]], dtype=np.float32)

        def encode(self, text: str) -> Any:
            return self.encode_document(text)

    monkeypatch.setattr(trg_memory, "VectorEncoder", Mock(return_value=Encoder()))
    worker = Worker(tmp_path, "mock", durable_remember=True)
    graph, builder, vectors = (
        worker.system.graph_db, worker.system.memory_builder, worker.system.vector_db,
    )
    rough = "我喜欢西林和"
    clean = "我喜欢《锡林河》。"
    node = EventNode(
        node_id="turn", timestamp=datetime(2026, 12, 6, tzinfo=UTC),
        content_narrative=rough, embedding_vector=[1., 0., 0., 0.],
        attributes={"source": "automatic", "role": "user", "session_id": "session",
                    "source_event_id": "evt", "keywords": ["staletoken"], "original_text": rough},
    )
    graph.add_node(node)
    assert vectors.add_vector(node.node_id, np.array(node.embedding_vector), {"custom": "keep"})
    builder.index_event(node.node_id, rough, node.attributes)
    builder.node_index["staletoken"] = {node.node_id}
    worker.save_remember_checkpoint()

    request = {"operation": "remember", "observations": [{
        "content": clean,
        "metadata": {"source": "voice_explicit", "explicit": True, "source_event_ids": ["evt"],
                     "entities": ["锡林河", "锡林河"]},
    }]}
    original_add = vectors.add_vector

    def reject_new(vector_id: str, vector: Any, metadata: dict[str, Any]) -> bool:
        if vector[1] == 1:
            return False
        return original_add(vector_id, vector, metadata)

    with monkeypatch.context() as patch:
        patch.setattr(vectors, "add_vector", reject_new)
        with pytest.raises(RuntimeError, match="corrected memory vector"):
            worker.handle(request)
    assert node.content_narrative == rough
    assert node.node_id in builder.node_index["staletoken"]
    assert vectors.get_vector("turn").vector.tolist() == [1., 0., 0., 0.]

    result = worker.handle(request)
    assert result["deduplicated"] == 1 and result["created"] == []
    assert list(graph.nodes) == ["turn"]
    assert node.content_narrative == node.attributes["original_text"] == clean
    assert node.attributes["raw_content"] == clean and node.attributes["raw_asr_text"] == rough
    assert node.attributes["entities"] == ["锡林河"]
    enricher = worker.system.trg_memory.keyword_enricher
    assert node.attributes["keywords"] == enricher.extract_keywords(clean)
    assert node.node_id not in builder.node_index.get("staletoken", ())
    assert node.node_id in builder.node_index["锡林河"]
    assert worker.system.query_engine.node_index is builder.node_index
    assert node.embedding_vector == vectors.get_vector("turn").vector.tolist() == [0., 1., 0., 0.]
    assert vectors.get_vector("turn").metadata["custom"] == "keep"
    persisted = Worker(tmp_path, "mock").system.graph_db.nodes["turn"]
    assert persisted.content_narrative == clean and persisted.attributes["raw_asr_text"] == rough


@pytest.mark.parametrize("empty_graph", [False, True])
def test_numpy_vector_store_reconciles_model_identity_at_equal_dimensions(
    tmp_path: Path, empty_graph: bool,
) -> None:
    np = pytest.importorskip("numpy")
    from boxagent.infrastructure.memory.jev_mem.core.graph_db import EventNode, NetworkXGraphDB
    from boxagent.infrastructure.memory.jev_mem.core.trg_memory import TemporalResonanceGraphMemory
    from boxagent.infrastructure.memory.jev_mem.core.vector_db import NumpyVectorDB

    graph = NetworkXGraphDB()
    prior = NumpyVectorDB(3, embedding_model="first:3")
    if not empty_graph:
        graph.add_node(EventNode(node_id="source", content_narrative="pottery",
                                 embedding_vector=[1., 0., 0.]))
        prior.add_vector("source", np.array([1., 0., 0.], dtype=np.float32))
    prior.save(str(tmp_path / "vectors"))
    graph.save(str(tmp_path / "graph.json"))
    encoder = SimpleNamespace(
        dimension=3, model_identifier="second:3",
        encode_document=Mock(return_value=np.asarray([[0., 1., 0.]], dtype=np.float32)),
    )
    memory = TemporalResonanceGraphMemory(
        encoder=encoder, vector_db=NumpyVectorDB(3), llm_backend=None,
    )
    memory.load(str(tmp_path))
    assert memory.vector_db.embedding_model == "second:3"
    if empty_graph:
        encoder.encode_document.assert_not_called()
        assert not memory.vector_db.exists("source")
        assert memory.vector_db.add_vector("new", np.array([0., 1., 0.], dtype=np.float32))
    else:
        assert encoder.encode_document.call_count == 1
        stored = memory.graph_db.get_node("source")
        assert stored.embedding_vector == [0., 1., 0.]
        assert json.loads((tmp_path / "vectors").read_text())["embedding_model"] == "second:3"
