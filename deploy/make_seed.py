"""Build the deployment seed bundle ``deploy/seed/`` from the local runtime (Phase 10).

Usage::

    python deploy/make_seed.py --demo-db <runtime>/demo/phase9_demo_<stamp>.db

The bundle contains only what the deployed demonstration needs, all already privacy-processed:

* ``index/`` — the official-source hybrid index (chunks, embeddings, manifest) built in Phase 3
  from the registered official pages (reconstructed corpus; never assignment-provided).
* ``sources/snapshots/`` — the sanitized official-page snapshots the index manifest references
  (needed for snapshot-hash verification and approval evidence checks).
* ``demo/phase9_demo.db`` + marker — the isolated Phase 9 demonstration database (historical
  reviews labelled historical, synthetic questions and review fixtures, TEST approvals, dry-run
  execution records only). It is copied with the SQLite backup API (read-only source).

The runtime database is never read or copied. Nothing is fetched from the network. A manifest
with SHA-256 digests is written to ``seed_manifest.json``. Reconstruction instructions:
``deploy/README.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "deploy" / "seed"
DEMO_NAME = "phase9_demo.db"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(ROOT / "src"))
    from groww_capstone.config import load_settings

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo-db", type=Path, required=True)
    args = ap.parse_args(argv)
    settings = load_settings()
    demo = args.demo_db.resolve()
    marker = demo.with_name(demo.name + ".demo.json")
    if not marker.is_file():
        print("refused: the demo database has no .demo.json marker (not a demonstration DB)")
        return 2
    runtime_db = (settings.resolved_runtime_dir / "capstone.db").resolve()
    if demo == runtime_db:
        print("refused: that is the runtime database")
        return 2

    if SEED.exists():
        shutil.rmtree(SEED)
    (SEED / "demo").mkdir(parents=True)
    shutil.copytree(settings.index_dir, SEED / "index")
    shutil.copytree(settings.snapshot_dir, SEED / "sources" / "snapshots")

    src = sqlite3.connect(f"file:{demo.as_posix()}?mode=ro", uri=True)
    dst = sqlite3.connect(SEED / "demo" / DEMO_NAME)
    src.backup(dst)
    integrity = dst.execute("PRAGMA integrity_check").fetchone()[0]
    version = dst.execute("PRAGMA user_version").fetchone()[0]
    dst.execute("PRAGMA journal_mode=DELETE")
    dst.close()
    src.close()
    meta = json.loads(marker.read_text(encoding="utf-8"))
    meta["deployment_seed_of"] = demo.name
    (SEED / "demo" / (DEMO_NAME + ".demo.json")).write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    files = sorted(p for p in SEED.rglob("*") if p.is_file())
    manifest = {
        "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "purpose": "Phase 10 deployment seed: isolated demonstration DB + official-source index",
        "demo_db_integrity": integrity,
        "demo_db_schema_version": version,
        "files": {p.relative_to(SEED).as_posix(): {"bytes": p.stat().st_size, "sha256": _sha(p)}
                  for p in files},
    }
    (SEED / "seed_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                             encoding="utf-8")
    print(json.dumps({"ok": integrity == "ok", "files": len(files), "schema_version": version,
                      "bytes": sum(p.stat().st_size for p in files)}))
    return 0 if integrity == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
