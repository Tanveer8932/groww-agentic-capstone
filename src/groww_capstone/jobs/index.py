"""Retrieval index commands (Phase 3). Output is safe metadata only.

    python -m groww_capstone.jobs.index build      # chunk verified snapshots, embed, write index
    python -m groww_capstone.jobs.index verify     # file hashes + snapshot/offset agreement
    python -m groww_capstone.jobs.index diagnose --query "..." [--scheme ID] [--top-k N]
                                                   # offline retrieval diagnostics (IDs + scores)
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from groww_capstone.config import Settings, load_settings
from groww_capstone.errors import AppError, PrivacyViolationError
from groww_capstone.knowledge.embeddings import Embedder, FastEmbedEmbedder
from groww_capstone.knowledge.index import build_index, load_index, verify_against_sources
from groww_capstone.knowledge.retrieval import HybridRetriever, RetrievalFilter
from groww_capstone.knowledge.snapshots import SnapshotStore
from groww_capstone.knowledge.source_registry import default_registry_path, load_registry
from groww_capstone.logging import configure_logging
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.storage.factory import open_storage


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def default_embedder(settings: Settings) -> FastEmbedEmbedder:
    return FastEmbedEmbedder(settings.embedding_model, cache_dir=settings.model_cache_dir)


def run(argv: list[str] | None = None, *, settings: Settings | None = None,
        embedder: Embedder | None = None) -> int:
    parser = argparse.ArgumentParser(prog="groww_capstone.jobs.index")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    sub.add_parser("verify")
    diag = sub.add_parser("diagnose")
    diag.add_argument("--query", required=True)
    diag.add_argument("--scheme", default=None)
    diag.add_argument("--top-k", type=int, default=None)
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    query = None
    if args.cmd == "diagnose":  # guard the query before anything else touches it
        try:
            query = guard_investor_question(args.query).value
        except PrivacyViolationError as exc:
            _print({"ok": False, "error": str(exc), "stage": "privacy_guard"})
            return 2
    try:
        settings = settings or load_settings()
        configure_logging(settings.log_level)
        registry = load_registry(default_registry_path())
        storage = open_storage(settings)
        store = SnapshotStore(settings.snapshot_dir)
        try:
            if args.cmd == "build":
                emb = embedder or default_embedder(settings)
                versions = {"fastembed": FastEmbedEmbedder.library_version()}
                manifest = build_index(settings.index_dir, registry=registry, storage=storage,
                                       store=store, embedder=emb, library_versions=versions)
                _print({"ok": True, "total_chunks": manifest["total_chunks"],
                        "embedder": manifest["embedder"],
                        "sources": [{k: s[k] for k in ("source_id", "revision",
                                                       "verification_status")}
                                    for s in manifest["sources"]]})
                return 0
            index = load_index(settings.index_dir, registry=registry)
            if args.cmd == "verify":
                report = verify_against_sources(index, storage, store)
                _print({"ok": report["ok"], "total_chunks": len(index),
                        "embedder": index.manifest["embedder"], **report})
                return 0 if report["ok"] else 1
            # diagnose: the query already passed the privacy guard; only IDs and scores are printed.
            assert query is not None
            emb = embedder or default_embedder(settings)
            retriever = HybridRetriever(index, emb, fusion=settings.retrieval_fusion,
                                        dense_weight=settings.retrieval_dense_weight)
            flt = RetrievalFilter(scheme_ids=frozenset({args.scheme, None})) if args.scheme else None
            result = retriever.retrieve(query, top_k=args.top_k or settings.retrieval_top_k,
                                        filters=flt)
            _print({"ok": True, "candidates": result.candidates, "empty_reason": result.empty_reason,
                    "hits": [{**h.features(), "section": h.chunk.section,
                              "topics": list(h.chunk.topics)} for h in result.hits]})
            return 0
        finally:
            storage.close()
    except AppError as exc:
        _print({"ok": False, "error": str(exc)})
        return 2


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
