"""Phase 5: migration 0004, approved-explainer lookup (isolated test fixtures only), approval-binding
previews, and the f08 KYC-documents regression (a known item, not an unseen evaluation)."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from fixtures import phase5
from fixtures.phase3_corpus import build_synthetic_corpus
from fixtures.phase4 import ask, investor_context
from integration.test_phase4_migration import NOW, _v2_database

from groww_capstone.approvals.binding import content_sha256
from groww_capstone.feedback import previews
from groww_capstone.feedback.service import WeeklyRunRequest
from groww_capstone.models.common import new_id
from groww_capstone.models.domain import ApprovalRecord
from groww_capstone.models.enums import DatasetKind, TargetType
from groww_capstone.rag.canonical import SqliteCanonicalExplainerLookup
from groww_capstone.storage.db import Database
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import isoformat_utc, utc_now


# ------------------------------------------------------------------ migration 0004
def test_v3_to_v4_migration_preserves_reviews_questions_and_runs(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    conn = _v2_database(path)
    conn.execute("INSERT INTO weekly_runs VALUES ('run_legacyrunxx','historical','2026-W38',"
                 "'2026-09-14','2026-09-20','2026-09-20','created',2,"
                 f"'Historical dataset: legacy',NULL,'{NOW}','{NOW}')")
    conn.close()
    db = Database(path)
    db.migrate()
    assert db.schema_version() == 7  # migrations 0005 (Phase 6), 0006 (Phase 7), 0007 (Phase 9) are additive
    assert db.query("PRAGMA foreign_keys")[0][0] == 1
    assert db.query("PRAGMA foreign_key_check") == []
    assert db.query("SELECT COUNT(*) n FROM reviews")[0]["n"] == 2
    assert db.query("SELECT status FROM investor_questions")[0]["status"] == "awaiting_human_review"
    run = db.query("SELECT * FROM weekly_runs")[0]
    assert (run["status"], run["analysis_revision"], run["external_actions"]) == ("created", 1, 0)
    with pytest.raises(sqlite3.IntegrityError):  # Phase 5 never records external actions
        db.execute("UPDATE weekly_runs SET external_actions = 1")
    db.close()


def test_primary_membership_is_unique_per_run(tmp_path: Path, storage: Storage) -> None:
    corpus = phase5.build_corpus(tmp_path, storage)
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS)
    out = phase5.service(storage, corpus.knowledge).run(
        WeeklyRunRequest(DatasetKind.HISTORICAL, phase5.WEEK, trigger_source="test"))
    themes = storage.weekly.themes(out.run_id)
    member = storage.weekly.theme_members(themes[0]["theme_id"])[0]["review_id"]
    with pytest.raises(sqlite3.IntegrityError):  # same review, second primary theme
        storage.db.execute("INSERT INTO theme_reviews (theme_id, review_id, run_id, is_primary)"
                           " VALUES (?,?,?,1)", (themes[1]["theme_id"], member, out.run_id))
    with pytest.raises(sqlite3.IntegrityError, match="another run"):
        storage.db.execute("INSERT INTO theme_reviews (theme_id, review_id, run_id, is_primary)"
                           " VALUES (?,?,'wrun_otherrunxxxx',0)", (themes[1]["theme_id"], member))


# ------------------------------------------------------------------ approved-explainer lookup
@pytest.fixture
def completed(tmp_path: Path, storage: Storage):  # type: ignore[no-untyped-def]
    corpus = phase5.build_corpus(tmp_path, storage)
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS)
    out = phase5.service(storage, corpus.knowledge).run(
        WeeklyRunRequest(DatasetKind.HISTORICAL, phase5.WEEK, trigger_source="test"))
    o = storage.weekly.explainer_outcome(out.run_id)
    assert o["outcome"] == "completed"
    return storage, out.run_id, o["explainer_id"], o["explainer_revision"]


def _approve_in_isolated_test_db(storage: Storage, explainer_id: str) -> None:
    """TEST FIXTURE ONLY: simulates a Phase 7 approval inside an isolated temporary database.
    Production code in Phase 5 never approves anything."""
    storage.db.execute("UPDATE canonical_explainers SET status = 'approved', approved_at = ?"
                       " WHERE explainer_id = ?", (isoformat_utc(utc_now()), explainer_id))


def test_only_approved_current_applicable_explainers_are_reusable(completed) -> None:  # type: ignore[no-untyped-def]
    storage, _, explainer_id, revision = completed
    lookup = SqliteCanonicalExplainerLookup(storage.db)
    assert lookup.find_approved("general.kyc") is None  # pending: not reusable
    _approve_in_isolated_test_db(storage, explainer_id)
    match = lookup.find_approved("general.kyc")
    assert match is not None and (match.explainer_id, match.revision) == (explainer_id, revision)
    stored = storage.weekly.explainer_sources(explainer_id, revision)
    assert [(s.source_id, s.source_revision, s.official_url) for s in match.sources] == \
        [(s["source_id"], s["source_revision"], s["official_url"]) for s in stored]
    assert lookup.find_approved("syn-alpha.kyc") is None  # general explainer ≠ scheme key
    # a newer snapshot of a cited source makes the explainer no longer current
    src = stored[0]["source_id"]
    storage.sources.add_revision(src, 99, "f" * 64, utc_now() + timedelta(minutes=5))
    assert lookup.find_approved("general.kyc") is None


def test_unverified_source_makes_approved_explainer_unusable(completed) -> None:  # type: ignore[no-untyped-def]
    storage, _, explainer_id, revision = completed
    _approve_in_isolated_test_db(storage, explainer_id)
    sid = storage.weekly.explainer_sources(explainer_id, revision)[1]["source_id"]
    storage.db.execute("UPDATE sources SET verification_status = 'stale' WHERE source_id = ?",
                       (sid,))
    assert SqliteCanonicalExplainerLookup(storage.db).find_approved("general.kyc") is None


# ------------------------------------------------------------------ previews and binding
def test_previews_bind_exact_revision_and_hash_without_executing(completed) -> None:  # type: ignore[no-untyped-def]
    storage, run_id, explainer_id, revision = completed
    docs = previews.docs_append_preview(storage, run_id)
    gmail = previews.gmail_draft_preview(storage, run_id)
    exp = previews.explainer_publication_preview(storage, explainer_id, revision)
    assert docs.content_sha256 == storage.weekly.pulse(run_id)["content_sha256"]
    assert docs.content_sha256 == content_sha256(docs.content)
    assert gmail.content_sha256 != docs.content_sha256  # separate bindings, never combined
    assert exp.content_sha256 == storage.weekly.explainer(explainer_id, revision)["content_sha256"]
    assert exp.content.count("https://") == 2
    binding = docs.content_binding()
    assert (binding.target_type, binding.target_id, binding.content_revision) == (
        TargetType.WEEKLY_PULSE, run_id, 1)
    assert previews.EXTERNAL_ACTIONS_EXECUTED is False
    assert storage.db.query("SELECT COUNT(*) n FROM approval_records")[0]["n"] == 0
    # the existing approval primitives accept the binding (isolated DB; still pending)
    storage.approvals.add(ApprovalRecord(approval_id=new_id("apr"), action=binding,
                                         created_at=utc_now()))
    storage.approvals.add(ApprovalRecord(approval_id=new_id("apr"),
                                         action=exp.content_binding(), created_at=utc_now()))
    rows = storage.db.query("SELECT status, content_sha256 FROM approval_records")
    assert {r["status"] for r in rows} == {"pending"}
    assert storage.db.query("SELECT COUNT(*) n FROM execution_ledger")[0]["n"] == 0


# ------------------------------------------------------------------ f08 regression (known item)
def test_kyc_documents_question_is_answered_from_document_evidence(tmp_path: Path,
                                                                   storage: Storage) -> None:
    """Regression for the Phase 4 fresh-set failure f08 (a KNOWN item — not an unseen
    evaluation). The drafter must pick the document sentence; the reviewer is unchanged."""
    corpus = build_synthetic_corpus(tmp_path, storage)
    run = ask(investor_context(corpus), "Which documents are required to complete KYC for "
                                        "mutual funds?")
    assert run.terminal.kind == "factual"
    assert "proof of identity" in run.terminal.body
    assert run.reviews[-1].verdict.value == "pass"
