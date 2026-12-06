"""Publish a coordinated graph, vector, keyword and claims checkpoint."""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from boxagent.core.atomic_directory import install_directory

from .claim_store import ClaimCardStore, sync_directory
from .graph_db import EventNode

if TYPE_CHECKING:
    from ..api.system import JevMemSystem

_STAGE = ".session-memory-staging"
_PENDING = ".session-memory-pending"
_VECTOR_SWAP = ".replace-vector-directory"
_VECTOR_INSTALL = ".session-install-vectors"


class PendingMemoryCommit(RuntimeError):
    """The durable checkpoint must be replayed before reads can resume."""


def recover_memory_transaction(cache: Path) -> None:
    """Finish publishing the durable redo checkpoint before using its views."""
    pending = cache / _PENDING
    stage = cache / _STAGE
    if stage.is_dir():
        shutil.rmtree(stage)
    if not pending.is_dir():
        return
    swap_vectors = (pending / _VECTOR_SWAP).is_file()
    if swap_vectors:
        temporary_dir = cache / _VECTOR_INSTALL
        if temporary_dir.is_dir():
            shutil.rmtree(temporary_dir)
        shutil.copytree(pending / "vectors", temporary_dir)
        try:
            _sync_artifacts(temporary_dir)
            install_directory(temporary_dir, cache / "vectors")
            sync_directory(cache)
        finally:
            if temporary_dir.is_dir():
                shutil.rmtree(temporary_dir)
    for source in sorted(pending.rglob("*")):
        relative = source.relative_to(pending)
        if (not source.is_file()
                or (swap_vectors and relative.parts[0] in {"vectors", _VECTOR_SWAP})):
            continue
        target = cache / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".session-install-{target.name}")
        shutil.copy2(source, temporary)
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        sync_directory(target.parent)
    sync_directory(cache)
    # All target files are durable before any redo files are removed.
    shutil.rmtree(pending)
    sync_directory(cache)


@dataclass
class MemoryTransaction:
    changed: bool = False


def publish_memory_checkpoint(system: JevMemSystem, store: ClaimCardStore) -> None:
    """Publish the current views together, with a durable redo on interruption."""
    builder = system.memory_builder
    cache = Path(builder.cache_dir)
    if store.path.parent.resolve() != cache.resolve():
        raise ValueError("The claim sidecar must share the graph cache directory")
    def write(stage: Path) -> None:
        try:
            system.save_memory(str(stage))
        finally:
            builder.cache_dir = cache
        if store.has_entries() or store.path.exists():
            store.save(stage / store.path.name)

    publish_memory_artifacts(cache, write)


def _sync_artifacts(stage: Path) -> None:
    for artifact in stage.rglob("*"):
        if artifact.is_file():
            with artifact.open("rb") as stream:
                os.fsync(stream.fileno())
    for directory in sorted(
        (path for path in stage.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        sync_directory(directory)
    sync_directory(stage)


def publish_memory_artifacts(
    cache: Path, write: Callable[[Path], None], *, swap_vectors: bool = False,
) -> None:
    """Publish prepared artifacts with a durable redo journal shared by all loads."""
    cache.mkdir(parents=True, exist_ok=True)
    recover_memory_transaction(cache)
    stage, pending = cache / _STAGE, cache / _PENDING
    stage.mkdir(mode=0o700)
    try:
        write(stage)
        if (swap_vectors and sys.platform in {"darwin", "linux"}
                and (stage / "vectors").is_dir()):
            (stage / _VECTOR_SWAP).touch()
        _sync_artifacts(stage)
        os.replace(stage, pending)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    try:
        sync_directory(cache)
        recover_memory_transaction(cache)
    except OSError as exc:
        raise PendingMemoryCommit("Memory checkpoint is pending publication") from exc


@contextmanager
def memory_transaction(
    system: JevMemSystem,
    store: ClaimCardStore,
    *,
    node_ids: set[str],
    vector_ids: set[str],
) -> Iterator[MemoryTransaction]:
    """Roll back mutations before publication and replay committed checkpoints."""
    builder, graph, vectors = system.memory_builder, system.graph_db, system.vector_db
    cache = Path(builder.cache_dir)
    recover_memory_transaction(cache)
    nodes = {key: node for key in node_ids if (node := graph.get_node(key)) is not None}
    event_fields = {
        key: (node.attributes, node.embedding_vector, node.content_narrative)
        for key, node in nodes.items()
        if isinstance(node, EventNode)
    }
    links = {link.link_id: link for node_id in nodes for _, link in graph.iter_neighbors(node_id)}
    index = {key: set(ids) for key, ids in builder.node_index.items()} if nodes else None
    previous_vectors = {key: vectors.get_vector(key) for key in vector_ids}
    previous_revision = store.revision
    transaction = MemoryTransaction()
    pending_error: PendingMemoryCommit | None = None
    try:
        with store.batch():
            yield transaction
            if transaction.changed or store.revision != previous_revision:
                try:
                    publish_memory_checkpoint(system, store)
                except PendingMemoryCommit as exc:
                    pending_error = exc
    except BaseException as exc:
        for key, node in nodes.items():
            if graph.get_node(key) is None:
                graph.add_node(node)
            if key in event_fields:
                attributes, embedding, text = event_fields[key]
                graph.update_node(key, {
                    "attributes": attributes, "embedding_vector": embedding,
                    "content_narrative": text,
                })
        current = {link.link_id for node_id in nodes for _, link in graph.iter_neighbors(node_id)}
        for link_id in current - links.keys():
            graph.delete_link(link_id)
        for link_id in links.keys() - current:
            graph.add_link(links[link_id])
        for key, entry in previous_vectors.items():
            if vectors.get_vector(key) is entry:
                continue
            if vectors.exists(key) and not vectors.delete_vector(key):
                raise RuntimeError("Could not roll back a vector") from exc
            if entry is not None and not vectors.add_vector(
                key, entry.vector, metadata=entry.metadata
            ):
                raise RuntimeError("Could not restore a previous vector") from exc
        if index is not None:
            builder.node_index.clear()
            builder.node_index.update(index)
        raise
    if pending_error is not None:
        raise pending_error
