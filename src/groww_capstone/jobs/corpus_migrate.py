"""Versioned, non-destructive corpus + index migration for an existing runtime volume (Phase 11).

    python -m groww_capstone.jobs.corpus_migrate status   [--plan deploy/corpus/corpus_v2.json]
    python -m groww_capstone.jobs.corpus_migrate apply    [--plan ...] [--resume]
    python -m groww_capstone.jobs.corpus_migrate rollback [--plan ...]

Why: the container entrypoint seeds files only where they are missing, so a new image cannot
update the corpus on an existing persistent volume. This job upgrades that volume in place.

Guarantees

* **Additive only.** It inserts new official sources (registry metadata, fetch attempts, revision
  1 of each pinned page, its snapshot) and swaps in a rebuilt index. It never deletes or rewrites a
  source revision, approval, question, weekly run, scheduler run, execution record or any other
  row, and never resets the database or the volume.
* **Pinned content.** The plan (``deploy/make_corpus_plan.py``) carries no source text, only
  URLs + SHA-256 pins. Pages are fetched through the normal ``SourceFetcher`` (exact registry
  allowlist, robots.txt honoured, no bypass) and stored only if the extracted content hash equals
  the pin; changed content is recorded as ``content_changed_since_pin`` and not used.
* **Pre-checks before any write:** plan/registry consistency, ``PRAGMA integrity_check``, and the
  base corpus check (every existing source's current revision must equal the plan's).
* **Partial-update protection.** Each source is ingested idempotently (a re-run finds the stored
  revision by hash). The index is rebuilt only when *every* pinned source is present; the build
  writes a staging directory, verifies it and swaps it in, then the chunk file must be
  byte-identical to the locally evaluated one and every indexed snapshot must re-verify — on any
  failure the pre-migration index is restored. An incomplete run leaves the previous, consistent
  index in place and is retried on the next start.
* **Rollback protection.** Before the first write: a SQLite backup of the database
  (``<db>.pre-<plan_id>.bak``) and a copy of the index (``index.pre-<plan_id>``). ``rollback``
  restores that index (new sources then stay registered but unindexed) and holds the plan so the
  next start does not re-apply it until ``apply --resume``. The DB backup is kept for an operator's
  manual restore; this job never restores it automatically (that would drop later approvals).
* **Idempotent.** When the database already holds every pinned revision and the index matches the
  target, ``apply`` changes nothing (no fetch, no rebuild) and reports ``already_applied``.

History is appended to ``<runtime>/corpus_migrations.json``. Output is safe metadata only.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from groww_capstone.config import Settings, load_settings
from groww_capstone.errors import AppError
from groww_capstone.knowledge.embeddings import Embedder
from groww_capstone.knowledge.fetcher import SourceFetcher
from groww_capstone.knowledge.index import (
    IndexIntegrityError,
    build_index,
    load_index,
    verify_against_sources,
)
from groww_capstone.knowledge.ingestion import ingest_source, sync_registry
from groww_capstone.knowledge.snapshots import SnapshotStore
from groww_capstone.knowledge.source_registry import (
    SourceRegistry,
    default_registry_path,
    load_registry,
)
from groww_capstone.logging import configure_logging
from groww_capstone.models.enums import VerificationStatus
from groww_capstone.storage.db import sqlite_path_from_url
from groww_capstone.storage.factory import open_storage
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import isoformat_utc, utc_now

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PLAN = ROOT / "deploy" / "corpus" / "corpus_v2.json"
STATE_FILE = "corpus_migrations.json"
PLAN_FORMAT = 1


class MigrationError(AppError):
    public_message = "The corpus migration could not be applied safely."


# ------------------------------------------------------------------ plan + state
def load_plan(path: Path, registry: SourceRegistry) -> dict[str, Any]:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise MigrationError("The corpus migration plan is missing or unreadable.") from None
    if plan.get("plan_format") != PLAN_FORMAT or not plan.get("plan_id"):
        raise MigrationError("Unsupported corpus migration plan format.")
    if plan.get("registry_version") != registry.version:
        raise MigrationError("The plan was made for a different source registry version.")
    for p in plan["pinned_sources"]:
        src = registry.get(p["source_id"])
        if src is None or src.official_url != p["official_url"]:
            raise MigrationError("A pinned source is not in the registry with the same URL.")
    for s in plan["target_index"]["sources"]:
        if registry.get(s["source_id"]) is None:
            raise MigrationError("A target index source is not registered.")
    return plan


def _state_path(settings: Settings) -> Path:
    return settings.resolved_runtime_dir / STATE_FILE


def read_state(settings: Settings) -> list[dict[str, Any]]:
    try:
        data = json.loads(_state_path(settings).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _append_state(settings: Settings, entry: dict[str, Any]) -> None:
    path = _state_path(settings)
    history = read_state(settings) + [entry]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(history, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _held(settings: Settings, plan_id: str) -> bool:
    mine = [e for e in read_state(settings) if e.get("plan_id") == plan_id
            and e.get("result") in ("applied", "already_applied", "rolled_back", "resumed")]
    return bool(mine) and mine[-1]["result"] == "rolled_back"


def _db_path(settings: Settings) -> Path:
    path = sqlite_path_from_url(settings.resolved_database_url)
    if not isinstance(path, Path):
        raise MigrationError("The corpus migration needs a file-based SQLite database.")
    return path


def _backup_paths(settings: Settings, plan_id: str) -> tuple[Path, Path]:
    db = _db_path(settings)
    return (db.with_name(f"{db.name}.pre-{plan_id}.bak"),
            settings.index_dir.with_name(f"{settings.index_dir.name}.pre-{plan_id}"))


# ------------------------------------------------------------------ inspection
def _index_view(index_dir: Path, registry: SourceRegistry) -> dict[str, Any] | None:
    try:
        idx = load_index(index_dir, registry=registry)
    except IndexIntegrityError:
        return None
    m = idx.manifest
    return {"total_chunks": m["total_chunks"], "chunks_sha256": m["files"]["chunks.jsonl"]["sha256"],
            "sources": sorted((s["source_id"], s["revision"], s["snapshot_sha256"])
                              for s in m["sources"])}


def _target_sources(plan: dict[str, Any]) -> list[tuple[str, int, str]]:
    return sorted((s["source_id"], s["revision"], s["snapshot_sha256"])
                  for s in plan["target_index"]["sources"])


def inspect(plan: dict[str, Any], *, settings: Settings, registry: SourceRegistry,
            storage: Storage) -> dict[str, Any]:
    pinned_ids = {p["source_id"] for p in plan["pinned_sources"]}
    base_mismatch = []
    for sid, rev, sha in _target_sources(plan):
        if sid in pinned_ids:
            continue
        latest = storage.sources.latest_revision(sid)
        if latest is None or latest.revision != rev or latest.content_sha256 != sha:
            base_mismatch.append(sid)
    present, missing = [], []
    for p in plan["pinned_sources"]:
        row = storage.sources.revision_by_hash(p["source_id"], p["content_sha256"])
        rec = storage.sources.get(p["source_id"])
        ok = (row is not None and row.revision == p["revision"] and rec is not None
              and rec.verification_status is VerificationStatus.VERIFIED)
        (present if ok else missing).append(p["source_id"])
    view = _index_view(settings.index_dir, registry)
    index_matches = bool(view) and view["chunks_sha256"] == plan["target_index"]["chunks_sha256"] \
        and view["sources"] == _target_sources(plan)
    return {"plan_id": plan["plan_id"], "base_mismatch": base_mismatch,
            "pinned_present": len(present), "pinned_missing": missing,
            "pinned_total": len(plan["pinned_sources"]),
            "index_loadable": view is not None,
            "index_total_chunks": view["total_chunks"] if view else None,
            "index_matches_target": index_matches,
            "held_after_rollback": _held(settings, plan["plan_id"]),
            "applied": not missing and index_matches}


def _integrity_ok(settings: Settings) -> bool:
    con = sqlite3.connect(f"file:{_db_path(settings).as_posix()}?mode=ro", uri=True)
    try:
        return con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        con.close()


def _backup(settings: Settings, plan_id: str) -> dict[str, str]:
    db_bak, idx_bak = _backup_paths(settings, plan_id)
    made = {}
    if not db_bak.exists():
        src = sqlite3.connect(f"file:{_db_path(settings).as_posix()}?mode=ro", uri=True)
        tmp = db_bak.with_name(db_bak.name + ".tmp")
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise MigrationError("The database backup failed its integrity check.")
        finally:
            dst.close()
            src.close()
        tmp.replace(db_bak)
        made["database_backup"] = db_bak.name
    if settings.index_dir.exists() and not idx_bak.exists():
        tmp_dir = idx_bak.with_name(idx_bak.name + ".tmp")
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir)
        shutil.copytree(settings.index_dir, tmp_dir)
        tmp_dir.rename(idx_bak)
        made["index_backup"] = idx_bak.name
    return made


def _restore_index(settings: Settings, plan_id: str, now: datetime) -> bool:
    _, idx_bak = _backup_paths(settings, plan_id)
    if not idx_bak.exists():
        return False
    current = settings.index_dir
    if current.exists():
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        current.rename(current.with_name(f"{current.name}.replaced-{stamp}"))
    shutil.copytree(idx_bak, current)
    return True


# ------------------------------------------------------------------ apply / rollback
def apply(plan: dict[str, Any], *, settings: Settings, registry: SourceRegistry,
          storage: Storage, store: SnapshotStore, fetcher_factory: Callable[[], SourceFetcher],
          embedder_factory: Callable[[], Embedder], resume: bool = False,
          now: datetime | None = None) -> dict[str, Any]:
    now = now or utc_now()
    plan_id = plan["plan_id"]
    report: dict[str, Any] = {"plan_id": plan_id, "started_at": isoformat_utc(now)}

    def finish(result: str, **extra: Any) -> dict[str, Any]:
        report.update(result=result, finished_at=isoformat_utc(utc_now()), **extra)
        if result != "already_applied" or not any(
                e.get("plan_id") == plan_id and e.get("result") in ("applied", "already_applied")
                for e in read_state(settings)):
            _append_state(settings, {k: v for k, v in report.items() if k != "outcomes"})
        return report

    if _held(settings, plan_id) and not resume:
        report.update(result="held_after_rollback", finished_at=isoformat_utc(utc_now()))
        return report
    if not _integrity_ok(settings):
        return finish("refused_integrity_check_failed")
    before = inspect(plan, settings=settings, registry=registry, storage=storage)
    report["before"] = before
    if before["base_mismatch"]:
        return finish("refused_base_corpus_mismatch")
    if before["applied"]:
        return finish("already_applied" if not resume else "resumed")

    report["backups"] = _backup(settings, plan_id)
    sync_registry(registry, storage)  # registry metadata only (never verification state)
    outcomes = []
    if before["pinned_missing"]:
        pins = {p["source_id"]: p for p in plan["pinned_sources"]}
        with fetcher_factory() as fetcher:
            for sid in before["pinned_missing"]:
                o = ingest_source(registry.require(sid), fetcher=fetcher, storage=storage,
                                  store=store, now=utc_now(),
                                  pinned_sha256=pins[sid]["content_sha256"])
                outcomes.append(o.as_dict())
    report["outcomes"] = outcomes
    mid = inspect(plan, settings=settings, registry=registry, storage=storage)
    if mid["pinned_missing"]:
        return finish("incomplete_index_unchanged", pinned_missing=mid["pinned_missing"],
                      after=mid)

    if not mid["index_matches_target"]:
        try:
            manifest = build_index(settings.index_dir, registry=registry, storage=storage,
                                   store=store, embedder=embedder_factory(), built_at=utc_now())
            built_sha = manifest["files"]["chunks.jsonl"]["sha256"]
            check = verify_against_sources(load_index(settings.index_dir, registry=registry),
                                           storage, store)
            if built_sha != plan["target_index"]["chunks_sha256"] or not check["ok"] \
                    or check["index_outdated"]:
                raise MigrationError("The rebuilt index does not match the evaluated target.")
        except AppError as exc:
            restored = _restore_index(settings, plan_id, utc_now())
            return finish("failed_index_restored" if restored else "failed_index_unverified",
                          error=exc.public_message, after=inspect(
                              plan, settings=settings, registry=registry, storage=storage))
    after = inspect(plan, settings=settings, registry=registry, storage=storage)
    if not after["applied"] or not _integrity_ok(settings):
        restored = _restore_index(settings, plan_id, utc_now())
        return finish("failed_index_restored" if restored else "failed_post_check", after=after)
    return finish("applied", after=after)


def rollback(plan: dict[str, Any], *, settings: Settings) -> dict[str, Any]:
    now = utc_now()
    restored = _restore_index(settings, plan["plan_id"], now)
    entry = {"plan_id": plan["plan_id"], "result": "rolled_back" if restored else "no_backup",
             "finished_at": isoformat_utc(now),
             "note": ("Pre-migration index restored; new sources stay registered but unindexed. "
                      "Database backup kept for manual restore; nothing deleted.")}
    if restored:
        _append_state(settings, entry)
    return entry


# ------------------------------------------------------------------ CLI
def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def run(argv: list[str] | None = None, *, settings: Settings | None = None,
        fetcher_factory: Callable[[], SourceFetcher] | None = None,
        embedder_factory: Callable[[], Embedder] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="groww_capstone.jobs.corpus_migrate")
    ap.add_argument("cmd", choices=["status", "apply", "rollback"])
    ap.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    ap.add_argument("--resume", action="store_true",
                    help="re-apply a plan that was rolled back")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        settings = settings or load_settings()
        configure_logging(settings.log_level)
        registry = load_registry(default_registry_path())
        plan = load_plan(args.plan, registry)
        if args.cmd == "rollback":
            out = rollback(plan, settings=settings)
            _print({"ok": out["result"] == "rolled_back", **out})
            return 0 if out["result"] == "rolled_back" else 1
        storage = open_storage(settings)
        try:
            if args.cmd == "status":
                _print({"ok": True, **inspect(plan, settings=settings, registry=registry,
                                               storage=storage),
                        "history": [e for e in read_state(settings)
                                    if e.get("plan_id") == plan["plan_id"]][-5:]})
                return 0
            from groww_capstone.jobs.index import default_embedder

            make_fetcher = fetcher_factory or (lambda: SourceFetcher(
                registry, timeout_seconds=settings.source_fetch_timeout_seconds,
                max_bytes=settings.source_max_response_bytes,
                max_attempts=settings.source_fetch_max_attempts,
                min_interval_seconds=settings.source_min_request_interval_seconds))
            out = apply(plan, settings=settings, registry=registry, storage=storage,
                        store=SnapshotStore(settings.snapshot_dir), fetcher_factory=make_fetcher,
                        embedder_factory=embedder_factory or (lambda: default_embedder(settings)),
                        resume=args.resume)
        finally:
            storage.close()
        ok = out["result"] in ("applied", "already_applied", "resumed", "held_after_rollback")
        _print({"ok": ok, **out})
        return 0 if ok else 1
    except AppError as exc:
        _print({"ok": False, "error": exc.public_message})
        return 2


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
