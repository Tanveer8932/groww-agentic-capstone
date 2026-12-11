"""Hybrid retrieval: BM25 (lexical) + dense cosine over the NumPy index (Phase 3).

BM25 implementation and the "candidate pool = dense ∪ lexical, then fuse" structure are adapted
from ``Nutrition Assistant/backend/app/rag/retrieve.py``. The nutrition re-ranking features,
aliases, synonyms, and score threshold were **not** carried over; the financial vocabulary below is
new, and thresholds are calibrated separately (docs/retrieval-evaluation.md).

Filters are **exact and applied before scoring**: allowed source IDs, scheme IDs (``None`` stands
for general/educational sources), plan types, and optionally topics. A chunk outside the filter can
never be returned, however similar it is. Retrieval never decides sufficiency: it returns scored
hits with their features, and the evidence grader decides.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from groww_capstone.config import FusionMethod
from groww_capstone.errors import AppError, ErrorCode
from groww_capstone.knowledge.chunking import Chunk
from groww_capstone.knowledge.embeddings import Embedder
from groww_capstone.knowledge.index import LoadedIndex

STOPWORDS = frozenset("""a an the and or of for to in on at by with from as is are was were be been do
does did can could should would will shall may might must i me my we you your it its they them their
this that these those what which who whom how much many when where why there here about than then so
not no if also just per any some more most very please tell know want get have has had""".split())
#: Financial spelling variants and abbreviations (applied after stemming, both sides).
SYNONYMS = {"ter": "expens", "expense": "expens", "expenses": "expens", "redeem": "redempt",
            "redemption": "redempt", "redemptions": "redempt", "repurchas": "redempt",
            "ekyc": "kyc", "ckyc": "kyc", "nav": "nav", "navs": "nav", "lockin": "lock",
            "locked": "lock", "charg": "fee", "fees": "fee", "elss": "elss", "taxsaver": "elss"}
RRF_K = 60


def _stem(t: str) -> str:
    if t.isdigit():
        return t
    for suf in ("ations", "ation", "ings", "ing", "ies", "ed", "es", "s"):
        if len(t) > len(suf) + 2 and t.endswith(suf):
            t = t[: -len(suf)]
            break
    return SYNONYMS.get(t, t)


def lex_tokens(text: str) -> list[str]:
    s = text.lower().replace("e-kyc", "ekyc").replace("lock-in", "lockin")
    s = s.replace("tax saver", "taxsaver")
    out = []
    for tok in re.findall(r"\d+(?:\.\d+)?|[a-z]+", s):
        if tok in STOPWORDS or (len(tok) == 1 and not tok.isdigit()):
            continue
        out.append(_stem(tok))
    return out


class BM25:
    def __init__(self, docs: Sequence[list[str]], k1: float = 1.2, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.tf = [Counter(d) for d in docs]
        self.len = np.array([len(d) for d in docs], dtype=np.float64)
        self.avg = float(self.len.mean()) if len(docs) else 0.0
        df = Counter(t for d in docs for t in set(d))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def scores(self, query: list[str], rows: Sequence[int]) -> np.ndarray:
        out = np.zeros(len(rows))
        for t in set(query):
            idf = self.idf.get(t)
            if idf is None:
                continue
            for j, i in enumerate(rows):
                f = self.tf[i].get(t)
                if f:
                    norm = 1 - self.b + self.b * self.len[i] / (self.avg or 1.0)
                    out[j] += idf * f * (self.k1 + 1) / (f + self.k1 * norm)
        return out


class RetrievalError(AppError):
    code = ErrorCode.VALIDATION_FAILED
    public_message = "Retrieval could not be performed."


@dataclass(frozen=True)
class RetrievalFilter:
    source_ids: frozenset[str] | None = None
    #: Allowed scheme IDs. ``None`` inside the set means general (non-scheme) sources.
    scheme_ids: frozenset[str | None] | None = None
    plan_types: frozenset[str] | None = None
    topics: frozenset[str] | None = None

    def allows(self, c: Chunk) -> bool:
        if self.source_ids is not None and c.source_id not in self.source_ids:
            return False
        if self.scheme_ids is not None and c.scheme_id not in self.scheme_ids:
            return False
        if self.plan_types is not None and c.plan_type not in self.plan_types:
            return False
        return not (self.topics is not None and not (set(c.topics) & self.topics))


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    dense: float
    bm25: float
    bm25_norm: float
    hybrid: float
    rank: int
    dense_rank: int
    lexical_rank: int

    def features(self) -> dict[str, object]:
        return {"chunk_id": self.chunk.chunk_id, "source_id": self.chunk.source_id,
                "dense": round(self.dense, 4), "bm25": round(self.bm25, 3),
                "hybrid": round(self.hybrid, 4), "rank": self.rank}


@dataclass
class RetrievalResult:
    hits: list[Hit]
    candidates: int
    empty_reason: str | None = None
    query_terms: list[str] = field(default_factory=list)


class HybridRetriever:
    def __init__(self, index: LoadedIndex, embedder: Embedder, *,
                 fusion: FusionMethod = FusionMethod.WEIGHTED, dense_weight: float = 0.5,
                 dense_pool: int = 30, lexical_pool: int = 15) -> None:
        if embedder.name != index.manifest.get("embedder"):
            raise RetrievalError("The query embedder does not match the index embedder.")
        self.index = index
        self.embedder = embedder
        self.fusion = fusion
        self.dense_weight = dense_weight
        self.dense_pool = dense_pool
        self.lexical_pool = lexical_pool
        self._bm25 = BM25([lex_tokens(c.embed_text) for c in index.chunks])

    def retrieve(self, query: str, *, top_k: int = 6,
                 filters: RetrievalFilter | None = None) -> RetrievalResult:
        terms = lex_tokens(query)
        flt = filters or RetrievalFilter()
        rows = [i for i, c in enumerate(self.index.chunks) if flt.allows(c)]
        if not rows:
            return RetrievalResult([], 0, "no_candidates_after_filter", terms)
        if not query.strip():
            return RetrievalResult([], len(rows), "empty_query", terms)
        qv = self.embedder.embed_query(query)
        dense = self.index.vectors[rows] @ qv.astype(np.float32)
        lexical = self._bm25.scores(terms, rows)
        d_order = np.argsort(-dense, kind="stable")
        l_order = np.argsort(-lexical, kind="stable")
        d_rank = np.empty(len(rows), dtype=int)
        l_rank = np.empty(len(rows), dtype=int)
        d_rank[d_order] = np.arange(1, len(rows) + 1)
        l_rank[l_order] = np.arange(1, len(rows) + 1)
        pool = set(d_order[: self.dense_pool].tolist())
        pool |= {int(j) for j in l_order[: self.lexical_pool] if lexical[j] > 0}
        max_lex = float(lexical.max()) if len(lexical) else 0.0
        scored = []
        for j in pool:
            lex_norm = float(lexical[j] / max_lex) if max_lex > 0 else 0.0
            if self.fusion is FusionMethod.RRF:
                fused = (1 / (RRF_K + d_rank[j]) + (1 / (RRF_K + l_rank[j]) if lexical[j] > 0 else 0))
                fused *= RRF_K / 2  # scale to roughly [0, 1]
            else:
                fused = self.dense_weight * float(dense[j]) + (1 - self.dense_weight) * lex_norm
            scored.append((fused, j, lex_norm))
        scored.sort(key=lambda x: (-x[0], rows[x[1]]))
        hits = [
            Hit(self.index.chunks[rows[j]], float(dense[j]), float(lexical[j]), lex_norm,
                float(fused), rank, int(d_rank[j]), int(l_rank[j]))
            for rank, (fused, j, lex_norm) in enumerate(scored[:top_k], start=1)
        ]
        return RetrievalResult(hits, len(rows), None if hits else "no_hits", terms)
