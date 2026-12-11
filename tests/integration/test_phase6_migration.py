"""Migration 0005 (Phase 6) is additive: a v4 database with reviews, questions and a weekly run
keeps every row unchanged; new columns get safe defaults; applied migrations are never edited."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from fixtures.phase5 import REVIEWS, import_rows

import groww_capstone.storage.db as dbmod
from groww_capstone.investor.service import InvestorQueueService
from groww_capstone.models.enums import QuestionOrigin
from groww_capstone.storage.db import Database, load_migrations
from groww_capstone.storage.repositories import Storage

NOW = "2026-12-07T06:00:00Z"


def test_v4_to_v5_preserves_rows_and_adds_defaults(tmp_path: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    all_migrations = load_migrations()
    monkeypatch.setattr(dbmod, "load_migrations",
                        lambda: [m for m in all_migrations if m.version <= 4])
    db = Database(tmp_path / "v4.db")
    db.migrate()
    assert db.schema_version() == 4
    storage = Storage(db)
    import_rows(storage, tmp_path, REVIEWS)
    svc = InvestorQueueService(storage.investor_queue, context_factory=lambda: None,  # type: ignore[arg-type,return-value]
                               now=lambda: datetime(2026, 3, 4, 6, 0, tzinfo=UTC))
    assert svc.submit("What documents are required for KYC?",
                      QuestionOrigin.SYNTHETIC_FIXTURE).accepted
    db.execute("INSERT INTO weekly_runs (run_id, mode, iso_week, window_start, window_end,"
               " as_of_date, status, review_count, period_label, insufficient_reason,"
               " analysis_revision, created_at, updated_at) VALUES ('wrun_legacyrunxx',"
               "'historical','2026-W10','2026-03-02','2026-03-08','2026-03-08',"
               "'insufficient_data',2,'Historical dataset: legacy','insufficient_reviews',1,"
               f"'{NOW}','{NOW}')")
    before = {t: [tuple(r) for r in db.query(f"SELECT * FROM {t} ORDER BY 1")]  # noqa: S608
              for t in ("reviews", "investor_questions", "weekly_runs")}
    checksums = {r["version"]: r["checksum"] for r in db.query(
        "SELECT version, checksum FROM schema_migrations")}

    monkeypatch.setattr(dbmod, "load_migrations", lambda: [m for m in all_migrations if m.version <= 5])
    assert db.migrate() == [5]
    assert db.schema_version() == 5
    assert db.query("PRAGMA foreign_key_check") == []
    assert {r["version"]: r["checksum"] for r in db.query(
        "SELECT version, checksum FROM schema_migrations WHERE version <= 4")} == checksums
    for table, rows in before.items():
        after = [tuple(r) for r in db.query(f"SELECT * FROM {table} ORDER BY 1")]  # noqa: S608
        assert [r[:len(rows[0])] for r in after] == rows  # old columns unchanged, in order
    q = db.query("SELECT scope_category, route FROM investor_questions")[0]
    assert (q["scope_category"], q["route"]) == (None, None)
    run = db.query("SELECT * FROM weekly_runs")[0]
    assert run["include_synthetic_questions"] == 0 and run["question_dataset_revision"] is None
    names = {r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert {"trg_question_group_append_only", "trg_canonical_reuse_append_only",
            "trg_weekly_run_question_identity_immutable", "trg_explainer_origin_immutable"} <= names
    with pytest.raises(Exception):
        db.execute("UPDATE weekly_runs SET include_synthetic_questions = 1")
    db.close()
