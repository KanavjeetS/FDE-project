"""Embeddings for chunks (PHASE_8_PLAN D2, task 8.3).

Model: BAAI/bge-small-en-v1.5 as fastembed serves it (384 dimensions, quantised ONNX). The weights
come from the Hugging Face repo Qdrant/bge-small-en-v1.5-onnx-Q, pinned to PINNED_REVISION, and are
cached under KL_MODEL_DIR (default data/work/models/hf). Runtime loads the pinned snapshot directly,
so no network call happens after the download.

Cache: a vector is stored once per chunk-text hash (sha256 of the chunk text, kl.embedding_cache).
A rerun therefore embeds nothing, and a changed chunk embeds only itself. Tests use HashEmbedder,
a deterministic fake, and never load the model.

Commands:
  python -m ct_knowledge.ingest.embed --download      fetch the pinned snapshot (needs approval)
  python -m ct_knowledge.ingest.embed --smoke 100     embed 100 chunks and report dim and time
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Protocol

MODEL_ID: Final = "BAAI/bge-small-en-v1.5"
HF_REPO: Final = "Qdrant/bge-small-en-v1.5-onnx-Q"
PINNED_REVISION: Final = "aa8f8b060edb00e03bfdd08813a2949946c8ba55"
DIM: Final = 384
BATCH_SIZE: Final = 64
THREADS: Final = 4
REPO_ROOT: Final = Path(__file__).resolve().parents[4]
DEFAULT_MODEL_DIR: Final = REPO_ROOT / "data/work/models/hf"


class Embedder(Protocol):
    """What the pipeline needs from an embedding model (PHASE_8_PLAN section 5)."""

    @property
    def dim(self) -> int: ...

    @property
    def model_id(self) -> str: ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class EmbeddingCache(Protocol):
    """Vectors by chunk-text hash, for one model id."""

    def get_many(self, hashes: Sequence[str], model_id: str) -> dict[str, list[float]]: ...

    def put_many(self, items: Mapping[str, list[float]], model_id: str) -> None: ...


def text_hash(text: str) -> str:
    """The cache key: sha256 hex of the chunk text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class HashEmbedder:
    """A deterministic fake: unit vectors from sha256 of the text. For tests and dry runs only."""

    model_id: Final = "hash-fake-384"

    @property
    def dim(self) -> int:
        return DIM

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    @staticmethod
    def _vector(text: str) -> list[float]:
        seed = hashlib.sha256(text.encode("utf-8")).digest()
        raw = b""
        counter = 0
        while len(raw) < DIM * 4:
            raw += hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            counter += 1
        values = [int.from_bytes(raw[i * 4 : i * 4 + 4], "big") / 2**31 - 1.0 for i in range(DIM)]
        norm = sum(v * v for v in values) ** 0.5
        return [v / norm for v in values]


def snapshot_dir(model_dir: Path) -> Path:
    """Where the hub cache keeps the pinned revision."""
    return model_dir / f"models--{HF_REPO.replace('/', '--')}" / "snapshots" / PINNED_REVISION


def download(model_dir: Path) -> Path:
    """Fetch the pinned revision into model_dir, hub cache layout. Returns the snapshot path."""
    from huggingface_hub import snapshot_download

    path = snapshot_download(repo_id=HF_REPO, revision=PINNED_REVISION, cache_dir=str(model_dir))
    return Path(path)


def _create_model(path: Path, threads: int) -> Any:
    from fastembed import TextEmbedding

    return TextEmbedding(model_name=MODEL_ID, specific_model_path=str(path), threads=threads)


class FastEmbedder:
    """fastembed on CPU over the pinned snapshot. The model loads on first use."""

    def __init__(self, model_dir: Path, *, threads: int = THREADS) -> None:
        self._path = snapshot_dir(model_dir)
        self._threads = threads
        self._model: Any = None

    @property
    def dim(self) -> int:
        return DIM

    @property
    def model_id(self) -> str:
        return MODEL_ID

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        if self._model is None:
            self._model = _create_model(self._path, self._threads)
        vectors = self._model.embed(list(texts), batch_size=BATCH_SIZE)
        return [[float(x) for x in vector] for vector in vectors]


class MemoryCache:
    """An in-process cache. Used by tests and by dry runs."""

    def __init__(self) -> None:
        self._items: dict[tuple[str, str], list[float]] = {}

    def get_many(self, hashes: Sequence[str], model_id: str) -> dict[str, list[float]]:
        return {h: self._items[(h, model_id)] for h in hashes if (h, model_id) in self._items}

    def put_many(self, items: Mapping[str, list[float]], model_id: str) -> None:
        for key, vector in items.items():
            self._items.setdefault((key, model_id), vector)


class PgEmbeddingCache:
    """kl.embedding_cache through a connection that may write it (the ingest role)."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def get_many(self, hashes: Sequence[str], model_id: str) -> dict[str, list[float]]:
        if not hashes:
            return {}
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT text_hash, embedding::text FROM kl.embedding_cache "
                "WHERE model_id = %s AND text_hash = ANY(%s)",
                (model_id, list(hashes)),
            )
            rows = cur.fetchall()
        return {
            str(h): [float(x) for x in str(vector).strip("[]").split(",")] for h, vector in rows
        }

    def put_many(self, items: Mapping[str, list[float]], model_id: str) -> None:
        if not items:
            return
        with self._conn.cursor() as cur:
            for key, vector in items.items():
                literal = "[" + ",".join(repr(float(x)) for x in vector) + "]"
                cur.execute(
                    "INSERT INTO kl.embedding_cache (text_hash, model_id, embedding) "
                    "VALUES (%s, %s, %s::vector) ON CONFLICT (text_hash) DO NOTHING",
                    (key, model_id, literal),
                )
        self._conn.commit()


@dataclass(frozen=True)
class EmbedResult:
    """Vectors in input order, the texts actually sent to the model, and the cache hits."""

    vectors: list[list[float]] = field(default_factory=list)
    embed_calls: int = 0
    cache_hits: int = 0


def embed_texts(texts: Sequence[str], embedder: Embedder, cache: EmbeddingCache) -> EmbedResult:
    """Embed the texts, reusing cached vectors by text hash. Duplicates in one batch embed once."""
    hashes = [text_hash(text) for text in texts]
    unique: dict[str, str] = {}
    for text, key in zip(texts, hashes, strict=True):
        unique.setdefault(key, text)
    found = cache.get_many(list(unique), embedder.model_id)
    missing = [key for key in unique if key not in found]
    if missing:
        fresh = embedder.embed([unique[key] for key in missing])
        new_items = dict(zip(missing, fresh, strict=True))
        cache.put_many(new_items, embedder.model_id)
        found.update(new_items)
    vectors = [found[key] for key in hashes]
    return EmbedResult(
        vectors=vectors, embed_calls=len(missing), cache_hits=len(unique) - len(missing)
    )


def _model_dir() -> Path:
    from ct_dataplane.db import settings

    configured = settings().get("KL_MODEL_DIR", "")
    if not configured:
        return DEFAULT_MODEL_DIR
    path = Path(configured)
    return path if path.is_absolute() else REPO_ROOT / path


def _smoke(model_dir: Path, count: int) -> dict[str, Any]:
    embedder = FastEmbedder(model_dir)
    texts = [
        f"Synthetic smoke chunk {number}: payment terms net {number % 90} days."
        for number in range(count)
    ]
    started = time.perf_counter()
    vectors = embedder.embed(texts)
    elapsed = time.perf_counter() - started
    return {
        "model": MODEL_ID,
        "revision": PINNED_REVISION,
        "dim": len(vectors[0]) if vectors else 0,
        "texts": count,
        "seconds": round(elapsed, 3),
        "seconds_per_100": round(elapsed * 100 / max(count, 1), 3),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ct_knowledge.ingest.embed")
    parser.add_argument(
        "--download", action="store_true", help="fetch the pinned snapshot into KL_MODEL_DIR"
    )
    parser.add_argument(
        "--smoke", type=int, default=0, help="embed this many synthetic chunks and report"
    )
    args = parser.parse_args(argv)
    if not args.download and not args.smoke:
        sys.stderr.write("nothing to do: pass --download or --smoke N\n")
        return 2
    model_dir = _model_dir()
    if args.download:
        path = download(model_dir)
        report = {
            "repo": HF_REPO,
            "revision": PINNED_REVISION,
            "model": MODEL_ID,
            "snapshot": str(path),
        }
        sys.stdout.write(json.dumps(report, sort_keys=True) + "\n")
    if args.smoke:
        sys.stdout.write(json.dumps(_smoke(model_dir, args.smoke), sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
