"""Write the versioned corpus migration plan ``deploy/corpus/corpus_v2.json`` (Phase 11).

Usage::

    python deploy/make_corpus_plan.py [--out deploy/corpus/corpus_v2.json]

The plan is built from the local runtime (read-only): the current retrieval index manifest and
the source revisions in the runtime database. It contains **no source text** — only source IDs,
URLs, revision numbers and SHA-256 content pins — because redistribution rights for full-text
copies of the official pages have not been established (AMFI's site states "All Rights
Reserved"). The deployment migration (``python -m groww_capstone.jobs.corpus_migrate apply``)
fetches each pinned page itself (registry allowlist, robots.txt honoured) and accepts only content
whose hash equals the pin, then rebuilds the index and checks that the chunk file is
byte-identical to the one evaluated locally (``target_index.chunks_sha256``).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE_SEED_MANIFEST = ROOT / "deploy" / "seed" / "index" / "manifest.json"


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(ROOT / "src"))
    from groww_capstone.config import load_settings
    from groww_capstone.knowledge.source_registry import default_registry_path, load_registry

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "deploy" / "corpus" / "corpus_v2.json")
    ap.add_argument("--plan-id", default="corpus-v2-phase11")
    args = ap.parse_args(argv)
    if args.out.exists():
        print("refused: plan file exists (a published plan is never rewritten; use a new id)")
        return 2
    settings = load_settings()
    registry = load_registry(default_registry_path())
    target = json.loads((settings.index_dir / "manifest.json").read_text(encoding="utf-8"))
    base = json.loads(BASE_SEED_MANIFEST.read_text(encoding="utf-8"))
    base_ids = {s["source_id"] for s in base["sources"]}

    db = settings.resolved_runtime_dir / "capstone.db"
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    pinned = []
    for s in target["sources"]:
        if s["source_id"] in base_ids:
            continue
        src = registry.require(s["source_id"])
        row = con.execute(
            "SELECT block_count, fact_count, extraction_status, last_checked_at FROM "
            "source_revisions WHERE source_id = ? AND revision = ? AND content_sha256 = ?",
            (s["source_id"], s["revision"], s["snapshot_sha256"])).fetchone()
        if row is None:
            print(f"refused: runtime DB has no revision for {s['source_id']}")
            return 2
        pinned.append({"source_id": s["source_id"], "official_url": src.official_url,
                       "publisher": src.publisher, "category": src.category.value,
                       "revision": s["revision"], "content_sha256": s["snapshot_sha256"],
                       "block_count": row[0], "fact_count": row[1], "extraction_status": row[2],
                       "verified_locally_at": row[3]})
    con.close()

    def index_view(m: dict) -> dict:
        return {"total_chunks": m["total_chunks"], "embedder": m["embedder"],
                "extractor_version": m["extractor_version"],
                "chunker_version": m["chunker_version"],
                "chunks_sha256": m["files"]["chunks.jsonl"]["sha256"],
                "sources": [{"source_id": s["source_id"], "revision": s["revision"],
                             "snapshot_sha256": s["snapshot_sha256"]} for s in m["sources"]]}

    plan = {
        "plan_format": 1,
        "plan_id": args.plan_id,
        "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "registry_version": registry.version,
        "purpose": ("Phase 11 official-corpus expansion: additive, non-destructive. Adds pinned "
                    "AMFI (Mutual Funds Sahi Hai) and HDFC Mutual Fund glossary pages and "
                    "rebuilds the index. Existing sources, revisions and all other data are "
                    "untouched."),
        "content_policy": ("No source text in this file. The migration fetches each URL itself "
                           "(registry allowlist, robots.txt honoured) and stores it only if the "
                           "extracted content hash equals content_sha256."),
        "base_index": index_view(base),
        "target_index": index_view(target),
        "pinned_sources": pinned,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                        newline="\n")
    print(json.dumps({"ok": True, "pinned": len(pinned), "base_chunks": base["total_chunks"],
                      "target_chunks": target["total_chunks"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
