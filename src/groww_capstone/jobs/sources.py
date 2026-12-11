"""Official source commands (Phase 3). All output is safe metadata (no source text).

    python -m groww_capstone.jobs.sources validate          # validate sources/registry.yaml
    python -m groww_capstone.jobs.sources ingest [--source ID ...]   # fetch official pages (network)
    python -m groww_capstone.jobs.sources status            # per-source verification status
    python -m groww_capstone.jobs.sources coverage          # factual topic coverage per scheme
    python -m groww_capstone.jobs.sources verify-snapshots  # re-hash stored snapshots
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from groww_capstone.config import Settings, load_settings
from groww_capstone.errors import AppError
from groww_capstone.knowledge.coverage import coverage_report, source_status
from groww_capstone.knowledge.fetcher import SourceFetcher
from groww_capstone.knowledge.index import IndexIntegrityError, load_index
from groww_capstone.knowledge.ingestion import ingest_all, sync_registry
from groww_capstone.knowledge.snapshots import SnapshotIntegrityError, SnapshotStore
from groww_capstone.knowledge.source_registry import default_registry_path, load_registry
from groww_capstone.logging import configure_logging
from groww_capstone.storage.factory import open_storage


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def run(argv: list[str] | None = None, *, settings: Settings | None = None,
        fetcher_factory: Any = None) -> int:
    parser = argparse.ArgumentParser(prog="groww_capstone.jobs.sources")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate")
    ing = sub.add_parser("ingest")
    ing.add_argument("--source", action="append", dest="sources")
    sub.add_parser("status")
    sub.add_parser("coverage")
    sub.add_parser("verify-snapshots")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        settings = settings or load_settings()
        configure_logging(settings.log_level)
        registry = load_registry(default_registry_path())
        if args.cmd == "validate":
            _print({"ok": True, "status": registry.status.value, "sources": len(registry.sources),
                    "schemes": len(registry.schemes),
                    "corpus_origins": sorted({s.corpus_origin.value for s in registry.sources}),
                    "approved_hosts": [h.hostname for h in registry.approved_hosts]})
            return 0
        storage = open_storage(settings)
        store = SnapshotStore(settings.snapshot_dir)
        try:
            if args.cmd == "ingest":
                unknown = set(args.sources or []) - {s.source_id for s in registry.sources}
                if unknown:
                    _print({"ok": False, "error": "unknown source id"})
                    return 2
                make = fetcher_factory or (lambda: SourceFetcher(
                    registry, timeout_seconds=settings.source_fetch_timeout_seconds,
                    max_bytes=settings.source_max_response_bytes,
                    max_attempts=settings.source_fetch_max_attempts,
                    min_interval_seconds=settings.source_min_request_interval_seconds))
                with make() as fetcher:
                    outcomes = ingest_all(registry, fetcher=fetcher, storage=storage, store=store,
                                          source_ids=args.sources)
                verified = sum(o.verification_status.value == "verified" for o in outcomes)
                _print({"ok": True, "attempted": len(outcomes), "verified": verified,
                        "outcomes": [o.as_dict() for o in outcomes]})
                return 0
            sync_registry(registry, storage)
            if args.cmd == "status":
                _print({"ok": True, "corpus_disclosure": registry.corpus_disclosure,
                        "sources": source_status(registry, storage,
                                                 freshness_days=settings.source_freshness_days)})
                return 0
            if args.cmd == "coverage":
                try:
                    index = load_index(settings.index_dir, registry=registry)
                except IndexIntegrityError:
                    index = None
                _print({"ok": True, "index_available": index is not None,
                        **coverage_report(registry, index)})
                return 0
            if args.cmd == "verify-snapshots":
                results = []
                for src in registry.sources:
                    rev = storage.sources.latest_revision(src.source_id)
                    if rev is None or rev.snapshot_relpath is None:
                        results.append({"source_id": src.source_id, "snapshot": "none"})
                        continue
                    try:
                        store.load(rev.snapshot_relpath, expected_sha256=rev.content_sha256)
                        results.append({"source_id": src.source_id, "revision": rev.revision,
                                        "snapshot": "ok"})
                    except SnapshotIntegrityError:
                        results.append({"source_id": src.source_id, "revision": rev.revision,
                                        "snapshot": "integrity_failed"})
                ok = all(r["snapshot"] in ("ok", "none") for r in results)
                _print({"ok": ok, "results": results})
                return 0 if ok else 1
        finally:
            storage.close()
    except AppError as exc:
        _print({"ok": False, "error": str(exc)})
        return 2
    return 2


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
