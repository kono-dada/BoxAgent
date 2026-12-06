"""Bounded local checks run in each component's isolated Python environment."""
from __future__ import annotations

import importlib
import json
import logging
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path
from typing import Literal, TypedDict

from boxagent.core.atomic_directory import install_directory
from boxagent.core.file_lock import LOCK_EX, LOCK_NB, flock
from boxagent.infrastructure.memory.embedding_model import (
    EMBEDDING_DIMENSION,
    EMBEDDING_FORMAT_VERSION,
    EMBEDDING_MARKER,
    EMBEDDING_REPO,
    EMBEDDING_REVISION,
)
from boxagent.infrastructure.memory.jev_mem.core.claim_store import sync_directory

Component = Literal["core", "embedding", "memory", "vision", "prepare-memory"]
_WEIGHT_NAME = "model.safetensors"
_ALLOW_PATTERNS = ["*.json", "*.txt", "*.model", "*.jinja", "*.safetensors",
                   "1_Pooling/*", "2_Normalize/*"]


class ProbeResult(TypedDict):
    state: Literal['ready', 'missing', 'unavailable']
    code: str


def _embedding_ready(embedding: Path, *, keep_multimodal: bool) -> bool:
    if not (embedding / _WEIGHT_NAME).is_file():
        return False
    try:
        marker: object = json.loads((embedding / EMBEDDING_MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(marker, dict)
        and marker.get("repo_id") == EMBEDDING_REPO
        and marker.get("revision") == EMBEDDING_REVISION
        and type(marker.get("format_version")) is int
        and marker["format_version"] == EMBEDDING_FORMAT_VERSION
        and type(marker.get("dimension")) is int
        and marker["dimension"] == EMBEDDING_DIMENSION
        and marker.get("mode") in (("full",) if keep_multimodal else ("text-only", "full"))
    )


def prune_embedding_model_text_only(source_dir: Path, dest_dir: Path) -> None:
    safetensors = importlib.import_module("safetensors")
    torch_io = importlib.import_module("safetensors.torch")
    with safetensors.safe_open(str(source_dir / _WEIGHT_NAME), framework="pt") as file:
        names = file.keys()
        tensors = {
            name: file.get_tensor(name)
            for name in names
            if not any(part in name.lower() for part in ("vision", "image", "audio"))
        }
        if not tensors:
            raise ValueError("Embedding checkpoint has no text tensors")
        torch_io.save_file(tensors, str(dest_dir / _WEIGHT_NAME), metadata=file.metadata())


def _prepare_embedding(target: Path, *, keep_multimodal: bool) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with (target.parent / ".boxagent-embedding.lock").open("a", encoding="utf-8") as lease:
        flock(lease, LOCK_EX | LOCK_NB)
        # Recover abandoned downloads if a previous installer was killed before cleanup.
        for stale in target.parent.glob(".embedding-stage-*"):
            if stale.is_dir() and not stale.is_symlink():
                shutil.rmtree(stale)
        if not _embedding_ready(target, keep_multimodal=keep_multimodal):
            _download_embedding(target, keep_multimodal=keep_multimodal)


def _download_embedding(target: Path, *, keep_multimodal: bool) -> None:
    with tempfile.TemporaryDirectory(prefix=".embedding-stage-", dir=target.parent) as directory:
        staging = Path(directory)
        download = staging / "download"
        prepared = staging / "prepared"
        prepared.mkdir()
        hub = importlib.import_module("huggingface_hub")
        hub.snapshot_download(
            repo_id=EMBEDDING_REPO, revision=EMBEDDING_REVISION, local_dir=str(download),
            allow_patterns=_ALLOW_PATTERNS, max_workers=2,
        )
        for source in download.rglob("*"):
            relative = source.relative_to(download)
            if (not source.is_file() or ".cache" in relative.parts
                    or source.suffix == ".safetensors" or source.name == EMBEDDING_MARKER):
                continue
            destination = prepared / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        if keep_multimodal:
            os.replace(download / _WEIGHT_NAME, prepared / _WEIGHT_NAME)
        else:
            prune_embedding_model_text_only(download, prepared)
            (download / _WEIGHT_NAME).unlink()
        (prepared / EMBEDDING_MARKER).write_text(json.dumps({
            "repo_id": EMBEDDING_REPO, "revision": EMBEDDING_REVISION,
            "mode": "full" if keep_multimodal else "text-only",
            "dimension": EMBEDDING_DIMENSION, "format_version": EMBEDDING_FORMAT_VERSION,
        }), encoding="utf-8")
        for artifact in prepared.rglob("*"):
            if artifact.is_file():
                with artifact.open("rb") as stream:
                    os.fsync(stream.fileno())
            elif artifact.is_dir():
                sync_directory(artifact)
        sync_directory(prepared)
        install_directory(prepared, target)
        sync_directory(target.parent)


def _cancel_preparation(_signum: int, _frame: object) -> None:
    raise SystemExit(1)


def check_component(component: Component, *, data: Path, model: Path) -> ProbeResult:
    if sys.version_info[:2] != (3, 12):
        return {"state": "unavailable", "code": "python_version_mismatch"}
    if component == "core":
        for name in (
            "ssl",
            "sqlite3",
            "pyaudio",
            "websockets",
            "PIL",
            "AppKit",
            "Quartz",
            "zstandard",
        ):
            importlib.import_module(name)
        return {'state': 'ready', 'code': ''}
    if component in ("embedding", "memory", "prepare-memory"):
        embedding = data / "models/embedding"
        option = os.environ.get("BOXAGENT_EMBEDDING_KEEP_MULTIMODAL", "").strip().lower()
        keep_multimodal = option in {"1", "true", "yes", "on"}
        ready = _embedding_ready(embedding, keep_multimodal=keep_multimodal)
        if component == "prepare-memory":
            _prepare_embedding(embedding, keep_multimodal=keep_multimodal)
            return {"state": "ready", "code": ""}
        if not ready:
            return {"state": "missing", "code": "embedding_missing"}
        if component == "embedding":
            return {"state": "ready", "code": ""}
        os.environ['BOXAGENT_EMBEDDING_MODEL'] = str(embedding)
        os.environ['HF_HUB_OFFLINE'] = '1'
        # Initialize the actual backend without touching the user's memory store.
        from boxagent.infrastructure.memory.jev_mem.worker import Worker
        with tempfile.TemporaryDirectory(prefix='boxagent-memory-probe-') as directory:
            worker = Worker(Path(directory), 'jev')
            result = worker.handle({'operation': 'health'})
            if result.get('status') != 'ready' or result.get('backend') != 'jev':
                return {'state': 'unavailable', 'code': 'memory_probe_failed'}
        return {'state': 'ready', 'code': ''}
    if not (model / 'model.safetensors').is_file():
        return {'state': 'missing', 'code': 'vision_model_missing'}
    mlx = importlib.import_module('mlx.core')
    array = mlx.array([1, 2, 3])
    mlx.eval(array)
    loader = importlib.import_module('mlx_vlm')
    loader.load(str(model))
    return {'state': 'ready', 'code': ''}


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "component", choices=("core", "memory", "vision", "embedding", "prepare-memory"),
    )
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    args = parser.parse_args()
    component: Component = args.component
    if component == "prepare-memory":
        signal.signal(signal.SIGTERM, _cancel_preparation)
    result: ProbeResult
    try:
        result = check_component(component, data=args.data, model=args.model)
    except Exception:
        # Exceptions and SDK responses may contain secrets. Only stable codes cross IPC.
        logging.getLogger(__name__).warning('Startup component check failed: %s', component)
        result = {'state': 'unavailable', 'code': f'{component}_probe_failed'}
    print(json.dumps(result), flush=True)
    raise SystemExit(0 if result['state'] == 'ready' else 1)
