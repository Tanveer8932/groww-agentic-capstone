"""Prepare an isolated demonstration database for the Phase 8 Streamlit walkthrough.

    python -m groww_capstone.jobs.ui_demo prepare [--week 2026-W38]

What it does (offline; nothing is approved, nothing is delivered):

1. Creates a **new** SQLite database under ``<runtime>/demo/`` and a ``<db>.demo.json`` marker next
   to it. Every page shows an "Isolated demonstration database" banner while that DB is in use.
2. Copies the official source metadata and the historical reviews from the runtime database,
   which is opened **read-only** and never changed.
3. Submits and processes five equivalent **SYNTHETIC** KYC questions through the real investor
   service, with their received time inside the selected historical IST week, so the weekly run
   for that week can count them (demonstration mode). They are labelled ``synthetic_fixture``.

It does **not** run the weekly analysis, approve anything, create operator accounts, or call any
external service. The operator performs those steps in the UI (see docs/demo-walkthrough.md).
The index and embedding model of the runtime directory are reused read-only.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from groww_capstone.config import load_settings
from groww_capstone.errors import AppError
from groww_capstone.investor.runtime import load_knowledge, make_context_factory
from groww_capstone.investor.service import InvestorQueueService
from groww_capstone.jobs.bidirectional_demo import KYC_PARAPHRASES, REUSE_QUESTION, _copy_runtime
from groww_capstone.jobs.index import default_embedder
from groww_capstone.logging import configure_logging
from groww_capstone.models.enums import QuestionOrigin
from groww_capstone.storage.db import Database, sqlite_path_from_url
from groww_capstone.storage.repositories import Storage
from groww_capstone.ui.readmodels import DEMO_MARKER_SUFFIX

LABEL = ("ISOLATED DEMONSTRATION DATABASE — copied historical reviews (historical, not current) "
         "and official source metadata; SYNTHETIC investor questions; no approvals; external "
         "actions must stay disabled or dry_run.")


def week_clock(week: str) -> datetime:
    """Wednesday 10:30 IST (05:00 UTC) of the ISO week."""
    year, wk = int(week[:4]), int(week.split("W")[1])
    return datetime.fromisocalendar(year, wk, 3).replace(hour=5, tzinfo=UTC)


def prepare(week: str, demo_dir: Path | None = None) -> dict[str, Any]:
    settings = load_settings()
    runtime_db = sqlite_path_from_url(settings.resolved_database_url)
    if not isinstance(runtime_db, Path) or not runtime_db.exists():
        raise AppError("The runtime database was not found. Run jobs.init_db and import data.")
    if runtime_db.with_name(runtime_db.name + DEMO_MARKER_SUFFIX).exists():
        raise AppError("The configured database is already a demonstration database. Unset "
                       "DATABASE_URL before preparing a new one.")
    target_dir = demo_dir or (runtime_db.parent / "demo")
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    db_path = target_dir / f"ui_demo_{stamp}.db"
    db = Database(db_path)
    db.migrate()
    storage = Storage(db)
    try:
        copied = _copy_runtime(runtime_db, db)
        knowledge = load_knowledge(settings, lambda: default_embedder(settings))
        if knowledge.index is None:
            raise AppError("The official source index is unavailable; build it first.")
        clock = {"t": week_clock(week)}

        def now() -> datetime:
            return clock["t"]

        service = InvestorQueueService(storage.investor_queue,
                                       context_factory=make_context_factory(settings, knowledge,
                                                                            storage),
                                       now=now, worker_id="wrk_uidemoprep")
        seeded = []
        for text in KYC_PARAPHRASES:
            clock["t"] += timedelta(minutes=3)
            res = service.submit(text, QuestionOrigin.SYNTHETIC_FIXTURE)
            if not res.accepted or res.question_id is None:
                raise AppError("A synthetic demonstration question was not accepted.")
            out = service.process_question(res.question_id)
            seeded.append({"question_id": res.question_id, "status": out.status})
    finally:
        storage.close()
    marker = {"label": LABEL, "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
              "week": week, "copied_from_runtime_read_only": copied,
              "synthetic_questions_seeded": len(seeded), "approvals_created": 0,
              "reuse_question_for_step_6": REUSE_QUESTION}
    db_path.with_name(db_path.name + DEMO_MARKER_SUFFIX).write_text(
        json.dumps(marker, indent=2), encoding="utf-8")
    return {"ok": True, "database": str(db_path), "database_url": f"sqlite:///{db_path.as_posix()}",
            "seeded": seeded, **marker}


def run(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m groww_capstone.jobs.ui_demo")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare", help="create an isolated demonstration database")
    p.add_argument("--week", default="2026-W38", help="historical IST ISO week (YYYY-Www)")
    args = ap.parse_args(argv)
    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        report = prepare(args.week)
    except AppError as exc:
        print(json.dumps({"ok": False, "error": exc.public_message}))
        return 2
    print(json.dumps(report, indent=2))
    print("\nNext: in a new PowerShell window set\n"
          f"  $env:DATABASE_URL = \"{report['database_url']}\"\n"
          "  $env:EXTERNAL_ACTION_MODE = \"dry_run\"\n"
          "then run: .\\.venv\\Scripts\\python -m streamlit run app/streamlit_app.py",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
