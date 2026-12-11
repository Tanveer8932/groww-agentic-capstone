"""Official knowledge (Phase 3).

* :mod:`~groww_capstone.knowledge.source_registry` — validated registry of the reconstructed official
  corpus; exact host/path/query allowlist; provenance (corpus origin, scheme, plan).
* :mod:`~groww_capstone.knowledge.fetcher` — SSRF-safe, robots-respecting, size/type-limited fetcher.
* :mod:`~groww_capstone.knowledge.extraction` / :mod:`~groww_capstone.knowledge.facts` — factual
  block extraction (untrusted HTML) and literal numeric-fact location.
* :mod:`~groww_capstone.knowledge.snapshots` / :mod:`~groww_capstone.knowledge.ingestion` —
  hash-verified, versioned snapshots and source status in the database.
* :mod:`~groww_capstone.knowledge.chunking`, :mod:`~groww_capstone.knowledge.embeddings`,
  :mod:`~groww_capstone.knowledge.index`, :mod:`~groww_capstone.knowledge.retrieval` — deterministic
  chunks, FastEmbed (BGE small) + BM25 hybrid retrieval over a NumPy index.
* :mod:`~groww_capstone.knowledge.coverage` — source status and factual-topic coverage reports.
"""
