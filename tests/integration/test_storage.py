"""SQLite storage: migrations, constraints, transactions, privacy at the write boundary,
approval invariants enforced by the schema."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fixtures.synthetic import SYNTH_PAN, SYNTH_PHONE

from groww_capstone.approvals.binding import content_sha256, destination_fingerprint, execution_id
from groww_capstone.errors import (
    MigrationError,
    PrivacyViolationError,
    StorageConstraintError,
    StorageError,
)
from groww_capstone.models.common import new_id, sha256_text
from groww_capstone.models.domain import (
    ApprovalAction,
    ApprovalRecord,
    EvidenceReference,
    ExecutionRecord,
    FactualReplyDraft,
    InvestorQuestion,
    SourceRecord,
    WeeklyRun,
)
from groww_capstone.models.enums import ActionType, ApprovalStatus
from groww_capstone.storage.db import Database, load_migrations
from groww_capstone.storage.repositories import Storage, reply_content_sha256

NOW = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
EXPECTED_TABLES = {
    "sources", "source_revisions", "review_imports", "reviews", "weekly_runs", "themes",
    "theme_reviews", "weekly_pulses", "pulse_quotes", "pulse_action_ideas", "investor_questions",
    "question_frequency_groups", "reply_drafts", "reply_draft_revisions", "reviewer_findings",
    "canonical_explainers", "explainer_sources", "approval_records", "execution_ledger",
    "schema_migrations",
}


def question(text: str = "What is an exit load?") -> InvestorQuestion:
    return InvestorQuestion(question_id=new_id("qst"), text=text, origin="synthetic_fixture",
                            received_at=NOW, iso_week="2026-W49")


def source(n: int = 1) -> SourceRecord:
    return SourceRecord(source_id=f"syn-src-{n}", title="Synthetic SID", publisher="Synthetic AMC",
                        official_url=f"https://docs.example-amc.test/schemes/{n}.pdf",
                        category="scheme_information_document")


# ------------------------------------------------------------------ initialization / migrations
def test_initialization_creates_schema_and_enforces_foreign_keys(storage: Storage) -> None:
    names = {r["name"] for r in storage.db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert EXPECTED_TABLES <= names
    assert storage.db.schema_version() == len(load_migrations())
    assert storage.db.query("PRAGMA foreign_keys")[0][0] == 1


def test_migrate_is_idempotent_and_records_checksums(storage: Storage) -> None:
    assert storage.db.migrate() == []
    rows = storage.db.query("SELECT version, checksum FROM schema_migrations")
    migrations = load_migrations()
    assert [r["version"] for r in rows] == [m.version for m in migrations]
    assert [r["checksum"] for r in rows] == [m.checksum for m in migrations]


def test_modified_applied_migration_is_refused(storage: Storage) -> None:
    storage.db.execute("UPDATE schema_migrations SET checksum = ? WHERE version = 1", ("0" * 64,))
    with pytest.raises(MigrationError):
        storage.db.migrate()


def test_data_persists_after_reopening(tmp_path: Path) -> None:
    path = tmp_path / "persist.db"
    db = Database(path)
    db.migrate()
    q = question()
    Storage(db).questions.add(q)
    db.close()
    reopened = Database(path)
    assert reopened.migrate() == []
    assert Storage(reopened).questions.get(q.question_id) == q
    reopened.close()


# ------------------------------------------------------------------ constraints / transactions
def test_foreign_keys_are_enforced(storage: Storage) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        with storage.db.transaction() as conn:
            conn.execute(
                "INSERT INTO reply_drafts (draft_id, question_id, kind, status, current_revision,"
                " created_at, updated_at) VALUES ('dft_x','qst_missing','factual','draft',1,'t','t')"
            )


def test_unique_constraints(storage: Storage) -> None:
    storage.sources.upsert(source(1))
    dup = source(2).model_copy(update={"official_url": source(1).official_url})
    with pytest.raises(StorageConstraintError):
        storage.sources.upsert(dup)
    q = question()
    storage.questions.add(q)
    with pytest.raises(StorageConstraintError):
        storage.questions.add(q)


def test_transaction_rollback_leaves_no_partial_writes(storage: Storage) -> None:
    q1, q2 = question(), question()
    with pytest.raises(RuntimeError):
        with storage.db.transaction():
            storage.questions.add(q1)
            storage.questions.add(q2)
            raise RuntimeError("simulated failure")
    assert storage.questions.get(q1.question_id) is None
    assert storage.questions.get(q2.question_id) is None


def test_check_constraints_backstop_models(storage: Storage) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        with storage.db.transaction() as conn:
            conn.execute(
                "INSERT INTO weekly_runs (run_id, mode, iso_week, window_start, window_end,"
                " as_of_date, status, review_count, period_label, created_at, updated_at)"
                " VALUES ('run_a','historical','2026-W38','2026-09-14','2026-09-20','2026-09-20',"
                " 'created', 1, 'Week 38', 't', 't')"
            )


# ------------------------------------------------------------------ privacy at the boundary
def test_repositories_refuse_unsanitized_text(storage: Storage) -> None:
    unsafe = question().model_construct(  # bypass model validation to hit the repository check
        question_id=new_id("qst"), text=f"my phone {SYNTH_PHONE}", origin="synthetic_fixture",
        status="received", intent=None, scheme_name=None, was_redacted=False,
        redaction_counts={}, received_at=NOW, iso_week="2026-W49", frequency_group_id=None,
    )
    with pytest.raises(PrivacyViolationError) as exc:
        storage.questions.add(unsafe)
    assert SYNTH_PHONE not in str(exc.value)
    dump = "\n".join(storage.db._conn.iterdump())  # noqa: SLF001 - test inspection
    assert SYNTH_PHONE not in dump


def test_unrelated_records_are_separate(storage: Storage) -> None:
    a, b = question("What is a lock-in period?"), question("What is an exit load?")
    storage.questions.add(a)
    storage.questions.add(b)
    assert storage.questions.get(a.question_id).text != storage.questions.get(b.question_id).text
    assert len(storage.questions.list_by_week("2026-W49")) == 2
    assert storage.questions.list_by_week("2026-W48") == []
    run = WeeklyRun(run_id=new_id("run"), mode="historical", iso_week="2026-W38",
                    window_start=date(2026, 9, 14), window_end=date(2026, 9, 20),
                    as_of_date=date(2026, 9, 20), status="insufficient_data", review_count=2,
                    period_label="Historical dataset — W38", insufficient_reason="insufficient_reviews",
                    created_at=NOW)
    storage.weekly_runs.add(run)
    assert storage.weekly_runs.get(run.run_id) == run


# ------------------------------------------------------------------ approval invariants
def _draft(question_id: str, revision: int, body: str) -> FactualReplyDraft:
    return FactualReplyDraft(
        draft_id="dft_fixeddraftid", question_id=question_id, revision=revision, body=body,
        citation=EvidenceReference(source_id="syn-src-1", source_revision=1,
                                   official_url=source(1).official_url, title="Synthetic SID"),
        sources_last_updated=date(2026, 12, 1), created_at=NOW,
    )


def _content_approval(target_id: str, revision: int, sha: str) -> ApprovalRecord:
    return ApprovalRecord(
        approval_id=new_id("apr"),
        action=ApprovalAction(kind="content_approval", action_type="content_review",
                              target_type="reply_draft", target_id=target_id,
                              content_revision=revision, content_sha256=sha),
        created_at=NOW,
    )


@pytest.fixture
def draft_setup(storage: Storage):
    storage.sources.upsert(source(1))
    q = question()
    storage.questions.add(q)
    d1 = _draft(q.question_id, 1, "The exit load is described in the scheme document.")
    storage.reply_drafts.create(d1)
    return storage, q, d1


def test_edit_invalidates_previous_approval(draft_setup) -> None:
    storage, q, d1 = draft_setup
    approval = _content_approval(d1.draft_id, 1, reply_content_sha256(d1))
    storage.approvals.add(approval)
    storage.approvals.decide(approval.approval_id, ApprovalStatus.APPROVED, "support-lead", NOW)
    assert storage.approvals.get(approval.approval_id).status is ApprovalStatus.APPROVED

    d2 = _draft(q.question_id, 2, "Edited: the exit load is described in the scheme document.")
    storage.reply_drafts.add_revision(d2)
    after = storage.approvals.get(approval.approval_id)
    assert after.status is ApprovalStatus.INVALIDATED
    assert after.invalidation_reason == "new_content_revision"
    with pytest.raises(StorageError):  # an invalidated approval cannot be re-decided
        storage.approvals.decide(approval.approval_id, ApprovalStatus.APPROVED, "x", NOW)


def test_binding_columns_are_immutable(draft_setup) -> None:
    storage, _, d1 = draft_setup
    approval = _content_approval(d1.draft_id, 1, reply_content_sha256(d1))
    storage.approvals.add(approval)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with storage.db.transaction() as conn:
            conn.execute("UPDATE approval_records SET content_sha256 = ? WHERE approval_id = ?",
                         ("b" * 64, approval.approval_id))


def _pulse_authorization(content_approval_id: str, run_id: str, sha: str,
                         fp: str, action: str = "google_docs_append") -> ApprovalRecord:
    return ApprovalRecord(
        approval_id=new_id("apr"), content_approval_id=content_approval_id, created_at=NOW,
        action=ApprovalAction(kind="action_authorization", action_type=action,
                              target_type="weekly_pulse", target_id=run_id, content_revision=1,
                              content_sha256=sha, destination_fingerprint=fp,
                              destination_label="pulse-doc"),
    )


@pytest.fixture
def pulse_content_approval(storage: Storage):
    run_id = new_id("run")
    sha = content_sha256("Historical dataset pulse body")
    ca = ApprovalRecord(
        approval_id=new_id("apr"), created_at=NOW,
        action=ApprovalAction(kind="content_approval", action_type="content_review",
                              target_type="weekly_pulse", target_id=run_id, content_revision=1,
                              content_sha256=sha),
    )
    storage.approvals.add(ca)
    return storage, ca, run_id, sha


def test_action_authorization_requires_approved_matching_content(pulse_content_approval) -> None:
    storage, ca, run_id, sha = pulse_content_approval
    fp = destination_fingerprint(ActionType.GOOGLE_DOCS_APPEND, document_id="doc-synthetic")
    with pytest.raises(StorageConstraintError):  # content approval still pending
        storage.approvals.add(_pulse_authorization(ca.approval_id, run_id, sha, fp))
    storage.approvals.decide(ca.approval_id, ApprovalStatus.APPROVED, "pm", NOW)
    with pytest.raises(StorageConstraintError):  # hash differs from approved content
        storage.approvals.add(_pulse_authorization(ca.approval_id, run_id, "c" * 64, fp))
    auth = _pulse_authorization(ca.approval_id, run_id, sha, fp)
    storage.approvals.add(auth)
    # Content approval does not authorize the other action (Gmail draft) by itself.
    gmail_fp = destination_fingerprint(ActionType.GMAIL_CREATE_DRAFT, recipients=["pm@x.test"])
    rows = storage.db.query(
        "SELECT COUNT(*) AS n FROM approval_records WHERE action_type='gmail_create_draft'"
    )
    assert rows[0]["n"] == 0 and gmail_fp != fp


def test_execution_ledger_prevents_duplicates_and_unapproved_runs(pulse_content_approval) -> None:
    storage, ca, run_id, sha = pulse_content_approval
    storage.approvals.decide(ca.approval_id, ApprovalStatus.APPROVED, "pm", NOW)
    fp = destination_fingerprint(ActionType.GOOGLE_DOCS_APPEND, document_id="doc-synthetic")
    auth = _pulse_authorization(ca.approval_id, run_id, sha, fp)
    storage.approvals.add(auth)
    record = ExecutionRecord(execution_id=execution_id(auth), approval_id=auth.approval_id,
                             action_type="google_docs_append", mode="dry_run", status="reserved",
                             created_at=NOW)
    with pytest.raises(StorageConstraintError):  # authorization not yet approved
        storage.executions.reserve(record)
    storage.approvals.decide(auth.approval_id, ApprovalStatus.APPROVED, "pm", NOW)
    storage.executions.reserve(record)
    with pytest.raises(StorageConstraintError):  # replay of the same execution
        storage.executions.reserve(record)
    with pytest.raises(StorageConstraintError):  # same approval, different execution id
        storage.executions.reserve(record.model_copy(update={"execution_id": "exe_" + "z" * 30}))
    assert storage.executions.get(record.execution_id).status == "reserved"


def test_withdrawn_content_approval_cascades_to_authorizations(pulse_content_approval) -> None:
    storage, ca, run_id, sha = pulse_content_approval
    storage.approvals.decide(ca.approval_id, ApprovalStatus.APPROVED, "pm", NOW)
    fp = destination_fingerprint(ActionType.GOOGLE_DOCS_APPEND, document_id="doc-synthetic")
    auth = _pulse_authorization(ca.approval_id, run_id, sha, fp)
    storage.approvals.add(auth)
    storage.approvals.decide(auth.approval_id, ApprovalStatus.APPROVED, "pm", NOW)
    with storage.db.transaction() as conn:  # e.g. a new pulse revision is stored
        conn.execute(
            "INSERT INTO weekly_runs (run_id, mode, iso_week, window_start, window_end, as_of_date,"
            " status, review_count, period_label, created_at, updated_at) VALUES"
            " (?, 'historical','2026-W38','2026-09-14','2026-09-20','2026-09-20','awaiting_approval',"
            " 25, 'Historical dataset — W38', 't', 't')", (run_id,))
        conn.execute(
            "INSERT INTO weekly_pulses (pulse_id, run_id, revision, status, author, body_markdown,"
            " word_count, content_sha256, created_at) VALUES (?, ?, 2, 'draft', 'human', 'x', 1, ?,"
            " '2026-12-06T10:00:00.000000Z')", (new_id("pls"), run_id, sha256_text("x")))
    assert storage.approvals.get(ca.approval_id).status is ApprovalStatus.INVALIDATED
    assert storage.approvals.get(auth.approval_id).status is ApprovalStatus.INVALIDATED
