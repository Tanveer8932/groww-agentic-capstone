"""Text embeddings (Phase 3).

* :class:`FastEmbedEmbedder` — FastEmbed + ``BAAI/bge-small-en-v1.5`` (ONNX, CPU, 384 dims), loaded
  lazily, model files cached in ``<RUNTIME_DATA_DIR>/models``. Queries get BGE's retrieval
  instruction; passages are embedded as given. Pattern adapted from
  ``Nutrition Assistant/backend/app/rag/embeddings.py``.
* :class:`HashingEmbedder` — a deterministic, dependency-free embedder for offline tests. It is a
  bag-of-hashed-tokens model, **not** a semantic model; results from it are never reported as
  retrieval quality.

Every vector is L2-normalised float32. The embedder's ``name`` is written to the index manifest
and a query embedder whose name differs from the index's is refused.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path
from typing import Protocol

import numpy as np

BGE_MODEL = "BAAI/bge-small-en-v1.5"
BGE_DIMENSIONS = 384
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "


class Embedder(Protocol):
    name: str
    dimensions: int

    def embed_passages(self, texts: Sequence[str]) -> np.ndarray: ...

    def embed_query(self, text: str) -> np.ndarray: ...


def l2_normalize(vectors: np.ndarray) -> np.ndarray:
    m = np.asarray(vectors, dtype=np.float64)
    if m.ndim == 1:
        m = m[None, :]
    if not np.isfinite(m).all():
        raise ValueError("embedding contains NaN or inf")
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    if (norms == 0).any():
        raise ValueError("embedding has zero norm")
    return (m / norms).astype(np.float32)


class FastEmbedEmbedder:
    def __init__(self, model_name: str = BGE_MODEL, cache_dir: Path | None = None,
                 local_files_only: bool = False) -> None:
        if model_name != BGE_MODEL:
            raise ValueError("only BAAI/bge-small-en-v1.5 is supported")
        self.name = f"fastembed:{model_name}"
        self.dimensions = BGE_DIMENSIONS
        self._cache_dir = cache_dir
        self._local_only = local_files_only
        self._model = None

    def _load(self):  # type: ignore[no-untyped-def]
        if self._model is None:
            from fastembed import TextEmbedding  # lazy: heavy import

            kwargs: dict[str, object] = {"threads": 1}
            if self._cache_dir is not None:
                kwargs["cache_dir"] = str(self._cache_dir)
            if self._local_only:
                kwargs["local_files_only"] = True
            self._model = TextEmbedding(BGE_MODEL, **kwargs)
        return self._model

    def _embed(self, texts: Sequence[str]) -> np.ndarray:
        rows = list(self._load().embed(list(texts), batch_size=16))
        if not rows:
            return np.zeros((0, self.dimensions), dtype=np.float32)
        out = l2_normalize(np.vstack(rows))
        if out.shape[1] != self.dimensions:
            raise ValueError("unexpected embedding dimensions")
        return out

    def embed_passages(self, texts: Sequence[str]) -> np.ndarray:
        return self._embed(texts)

    def embed_query(self, text: str) -> np.ndarray:
        return self._embed([QUERY_INSTRUCTION + text])[0]

    @staticmethod
    def library_version() -> str | None:
        try:
            return metadata.version("fastembed")
        except metadata.PackageNotFoundError:
            return None


class HashingEmbedder:
    """Deterministic offline embedder (tests only; not semantic)."""

    def __init__(self, dimensions: int = 256) -> None:
        self.name = f"hashing:{dimensions}"
        self.dimensions = dimensions

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(self.dimensions, dtype=np.float64)
        tokens = re.findall(r"[a-z0-9]+", text.lower())
        for tok in tokens + [a + "_" + b for a, b in zip(tokens, tokens[1:], strict=False)]:
            h = int.from_bytes(hashlib.sha256(tok.encode()).digest()[:8], "big")
            v[h % self.dimensions] += 1.0 if (h >> 63) == 0 else -1.0
        if not v.any():
            v[0] = 1.0
        return v

    def embed_passages(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dimensions), dtype=np.float32)
        return l2_normalize(np.vstack([self._vec(t) for t in texts]))

    def embed_query(self, text: str) -> np.ndarray:
        return l2_normalize(self._vec(text))[0]
