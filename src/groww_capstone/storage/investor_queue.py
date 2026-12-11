"""Persistent investor question queue (Phase 4) — SQLite implementation behind a Protocol.

Lifecycle (``investor_questions.status``)::

    pending ──claim──▶ processing ──complete──▶ awaiting_human_review ──(Phase 7)──▶ approved|rejected
       ▲                  │  │
       └──retryable error─┘  └──attempts exhausted──▶ failed (+ explicit fallback draft)
       └──lease expired (crash) ── recover_abandoned

* **Concurrency**: a claim is one ``UPDATE … WHERE status='pending'`` inside ``BEGIN IMMEDIATE``; only
  one worker can win. Completion re-checks the lease owner in the same transaction, so a worker
  whose lease was recovered cannot write a draft.
* **Atomicity**: the draft, its revision, claim evidence, every review round and finding, the
  processing-run record, and the question's new status are written in ONE transaction.
* **Idempotency**: a question is processed only from ``pending``; one agent draft per question
  (``UNIQUE(question_id)``); repeated submissions with the same submission key return the
  existing question. Retries never create new question rows, so they never inflate counts.
* **History**: approved/rejected questions and drafts cannot be overwritten (DB triggers).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from groww_capstone.errors import StorageError
from groww_capstone.models.common import new_id
from groww_capstone.models.domain import InvestorQuestion, ReplyDraft
from groww_capstone.models.enums import QuestionStatus, ReplyKind
from groww_capstone.storage.db import Database, translate_integrity_error
from groww_capstone.storage.repositories import (
    DraftRevisionMeta,
    SqliteQuestionRepository,
    SqliteReplyDraftRepository,
    _ensure_sanitized,
)
from groww_capstone.timeutils import isoformat_utc, parse_utc


class LeaseLostError(StorageError):
    public_message = "The processing lease for this question is no longer held."


@dataclass(frozen=True)
class Claim:
    question_id: str
    run_id: str
    attempt: int
    worker_id: str


@dataclass(frozen=True)
class ReviewRecordRow:
    """One review round, ready to store (statuses and codes only)."""

    review_round: int
    verdict: str
    grounding_status: str
    responsiveness_status: str
    citation_status: str
    compliance_status: str
    privacy_status: str
    remediation: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    llm_opinion: str
    reviewer_version: str
    findings: tuple[tuple[str, str, str, bool], ...]  # (check, code, severity, passed)


@dataclass(frozen=True)
class CompletionRecord:
    draft: ReplyDraft
    meta: DraftRevisionMeta
    reviews: tuple[ReviewRecordRow, ...]
    terminal_outcome: ReplyKind
    final_status: QuestionStatus  # awaiting_human_review, or failed for a failure fallback
    intent: str | None
    scheme_id: str | None
    scheme_name: str | None
    plan_type: str | None
    topic: str | None
    factual_intent: str | None
    frequency_eligible: bool
    retrieval_attempts: int
    reviewer_revisions: int
    llm_requests: int
    trace: tuple[dict[str, Any], ...]
    error_code: str | None = None
    # ---- Phase 6
    scope_category: str | None = None  # orchestrator scope category (frequency eligibility)
    route: str | None = None
    canonical_lookups: tuple[dict[str, Any], ...] = ()  # reuse decisions (codes and IDs only)


@dataclass(frozen=True)
class EligibleOccurrence:
    occurrence_id: str
    question_id: str
    origin: str
    received_at: datetime
    iso_week: str
    scheme_id: str | None
    plan_type: str | None
    topic: str | None
    factual_intent: str | None
    terminal_outcome: str | None


class InvestorQueueRepository(Protocol):
    def submit(self, question: InvestorQuestion, submission_key: str | None) -> tuple[str, bool]: ...
    def claim(self, question_id: str, worker_id: str, now: datetime,
              lease_seconds: int) -> Claim | None: ...
    def next_pending(self) -> str | None: ...
    def complete(self, claim: Claim, record: CompletionRecord, now: datetime) -> str: ...
    def release_for_retry(self, claim: Claim, error_code: str, now: datetime) -> None: ...
    def recover_abandoned(self, now: datetime) -> list[str]: ...
    def eligible_occurrences(self, iso_week: str, *,
                             include_synthetic: bool = False) -> list[EligibleOccurrence]: ...


class SqliteInvestorQueueRepository:
    def __init__(self, db: Database) -> None:
        self._db = db
        self._questions = SqliteQuestionRepository(db)
        self._drafts = SqliteReplyDraftRepository(db)

    # ------------------------------------------------------------------ intake
    def submit(self, question: InvestorQuestion, submission_key: str | None) -> tuple[str, bool]:
        """Store a sanitized question as ``pending``. Returns (question_id, created). The same
        submission key returns the existing question (accidental double submission)."""
        try:
            with self._db.transaction() as conn:
                if submission_key is not None:
                    row = conn.execute("SELECT question_id FROM investor_questions"
                                       " WHERE submission_key = ?", (submission_key,)).fetchone()
                    if row is not None:
                        return row["question_id"], False
                self._questions.add(question, submission_key=submission_key, conn=conn)
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None
        return question.question_id, True

    # ------------------------------------------------------------------ claiming
    def next_pending(self) -> str | None:
        rows = self._db.query("SELECT question_id FROM investor_questions WHERE status = 'pending'"
                              " ORDER BY received_at, question_id LIMIT 1")
        return rows[0]["question_id"] if rows else None

    def claim(self, question_id: str, worker_id: str, now: datetime,
              lease_seconds: int) -> Claim | None:
        """Atomically move ``pending → processing``. ``None`` if anyone else has it or it is not
        pending (already processed, awaiting review, decided)."""
        expires = isoformat_utc(now + timedelta(seconds=lease_seconds))
        run_id = new_id("prun")
        with self._db.transaction() as conn:
            cur = conn.execute(
                "UPDATE investor_questions SET status = 'processing', lease_owner = ?,"
                " lease_expires_at = ?, attempt_count = attempt_count + 1, updated_at = ?"
                " WHERE question_id = ? AND status = 'pending'",
                (worker_id, expires, isoformat_utc(now), question_id))
            if cur.rowcount != 1:
                return None
            attempt = conn.execute("SELECT attempt_count FROM investor_questions"
                                   " WHERE question_id = ?", (question_id,)).fetchone()[0]
            conn.execute(
                "INSERT INTO question_processing_runs (run_id, question_id, attempt, worker_id,"
                " started_at) VALUES (?,?,?,?,?)",
                (run_id, question_id, attempt, worker_id, isoformat_utc(now)))
        return Claim(question_id, run_id, int(attempt), worker_id)

    def _assert_lease(self, conn: sqlite3.Connection, claim: Claim) -> None:
        row = conn.execute("SELECT status, lease_owner FROM investor_questions"
                           " WHERE question_id = ?", (claim.question_id,)).fetchone()
        if row is None or row["status"] != "processing" or row["lease_owner"] != claim.worker_id:
            raise LeaseLostError()

    # ------------------------------------------------------------------ completion
    def complete(self, claim: Claim, record: CompletionRecord, now: datetime) -> str:
        """Persist the terminal draft and everything about it, atomically. Returns draft_id."""
        _ensure_sanitized(record.scheme_name)
        if record.final_status not in (QuestionStatus.AWAITING_HUMAN_REVIEW,
                                       QuestionStatus.FAILED):
            raise StorageError("Processing ends awaiting human review (or failed).")
        ts = isoformat_utc(now)
        draft = record.draft
        try:
            with self._db.transaction() as conn:
                self._assert_lease(conn, claim)
                self._drafts.create(draft, record.meta, conn=conn)
                for rv in record.reviews:
                    conn.execute(
                        "INSERT INTO reviewer_results (draft_id, revision, review_round, verdict,"
                        " grounding_status, responsiveness_status, citation_status,"
                        " compliance_status, privacy_status, remediation_json,"
                        " evidence_refs_json, llm_opinion, reviewer_version, created_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (draft.draft_id, draft.revision, rv.review_round, rv.verdict,
                         rv.grounding_status, rv.responsiveness_status, rv.citation_status,
                         rv.compliance_status, rv.privacy_status,
                         json.dumps(list(rv.remediation)), json.dumps(list(rv.evidence_refs)),
                         rv.llm_opinion, rv.reviewer_version, ts))
                    for check, code, severity, passed in rv.findings:
                        conn.execute(
                            "INSERT INTO reviewer_findings (finding_id, draft_id, revision,"
                            " check_name, passed, severity, detail_code, created_at,"
                            " review_round) VALUES (?,?,?,?,?,?,?,?,?)",
                            (new_id("fnd"), draft.draft_id, draft.revision, check, int(passed),
                             severity, code, ts, rv.review_round))
                eligible = (record.frequency_eligible
                            and record.final_status is QuestionStatus.AWAITING_HUMAN_REVIEW)
                conn.execute(
                    "UPDATE investor_questions SET status = ?, terminal_outcome = ?, intent = ?,"
                    " scheme_id = ?, scheme_name = ?, plan_type = ?, topic = ?,"
                    " factual_intent = ?, frequency_eligible = ?, lease_owner = NULL,"
                    " lease_expires_at = NULL, last_error_code = ?, completed_at = ?,"
                    " updated_at = ?, scope_category = ?, route = ? WHERE question_id = ?",
                    (record.final_status.value, record.terminal_outcome.value, record.intent,
                     record.scheme_id, record.scheme_name, record.plan_type, record.topic,
                     record.factual_intent, int(eligible), record.error_code, ts, ts,
                     record.scope_category, record.route, claim.question_id))
                # a canonical candidate is only offered on the first pass, so review round 1
                # is the independent reviewer's verdict on it
                first_verdict = record.reviews[0].verdict if record.reviews else None
                for lk in record.canonical_lookups:
                    decision = lk.get("decision")
                    if decision not in ("accepted", "rejected", "no_candidate"):
                        continue  # "skipped" (regeneration) is a trace event, not a lookup
                    conn.execute(
                        "INSERT INTO canonical_reuse_log (reuse_id, question_id,"
                        " processing_run_id, topic_key, explainer_id, explainer_revision,"
                        " decision, reason_code, cited_source_id, cited_source_revision,"
                        " fresh_retrievals, reviewer_verdict, created_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (new_id("cru"), claim.question_id, claim.run_id, lk.get("topic_key"),
                         lk.get("explainer_id"), lk.get("explainer_revision"), decision,
                         lk.get("reason"), lk.get("cited_source_id"),
                         lk.get("cited_source_revision"), int(lk.get("fresh_retrievals") or 0),
                         first_verdict if decision == "accepted" else None, ts))
                conn.execute(
                    "UPDATE question_processing_runs SET finished_at = ?, outcome = ?,"
                    " terminal_outcome = ?, error_code = ?, retrieval_attempts = ?,"
                    " reviewer_revisions = ?, llm_requests = ?, trace_json = ? WHERE run_id = ?",
                    (ts, "completed" if record.final_status is QuestionStatus.AWAITING_HUMAN_REVIEW
                     else "failed", record.terminal_outcome.value, record.error_code,
                     min(record.retrieval_attempts, 4), record.reviewer_revisions,
                     record.llm_requests, json.dumps(list(record.trace)), claim.run_id))
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None
        return draft.draft_id

    def release_for_retry(self, claim: Claim, error_code: str, now: datetime) -> None:
        ts = isoformat_utc(now)
        with self._db.transaction() as conn:
            self._assert_lease(conn, claim)
            conn.execute(
                "UPDATE investor_questions SET status = 'pending', lease_owner = NULL,"
                " lease_expires_at = NULL, last_error_code = ?, updated_at = ?"
                " WHERE question_id = ?", (error_code, ts, claim.question_id))
            conn.execute(
                "UPDATE question_processing_runs SET finished_at = ?, outcome = 'failed',"
                " error_code = ? WHERE run_id = ?", (ts, error_code, claim.run_id))

    def recover_abandoned(self, now: datetime) -> list[str]:
        """Questions whose processing lease expired (worker crashed) go back to ``pending``."""
        ts = isoformat_utc(now)
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT question_id FROM investor_questions WHERE status = 'processing'"
                " AND lease_expires_at < ?", (ts,)).fetchall()
            ids = [r["question_id"] for r in rows]
            for qid in ids:
                conn.execute(
                    "UPDATE investor_questions SET status = 'pending', lease_owner = NULL,"
                    " lease_expires_at = NULL, last_error_code = 'lease_expired', updated_at = ?"
                    " WHERE question_id = ? AND status = 'processing'", (ts, qid))
                conn.execute(
                    "UPDATE question_processing_runs SET finished_at = ?, outcome = 'abandoned',"
                    " error_code = 'lease_expired' WHERE question_id = ? AND finished_at IS NULL",
                    (ts, qid))
        return ids

    # ------------------------------------------------------------------ reads (safe metadata)
    def get(self, question_id: str) -> InvestorQuestion | None:
        return self._questions.get(question_id)

    def list_questions(self, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        sql = ("SELECT question_id, occurrence_id, origin, status, terminal_outcome, intent,"
               " scheme_id, plan_type, topic, factual_intent, frequency_eligible, was_redacted,"
               " received_at, iso_week, attempt_count, last_error_code FROM investor_questions")
        params: tuple[object, ...] = ()
        if status:
            sql += " WHERE status = ?"
            params = (status,)
        sql += " ORDER BY received_at DESC, question_id LIMIT ?"
        return [dict(r) for r in self._db.query(sql, (*params, limit))]

    def counts_by_status(self) -> dict[str, int]:
        return {r["status"]: r["n"] for r in self._db.query(
            "SELECT status, COUNT(*) AS n FROM investor_questions GROUP BY status")}

    def draft_for_question(self, question_id: str) -> dict[str, Any] | None:
        rows = self._db.query(
            "SELECT d.draft_id, d.kind, d.status, d.current_revision, d.reviewer_verdict,"
            " d.processing_run_id, r.body, r.routing_note, r.citation_source_id,"
            " r.citation_source_revision, r.sources_last_updated, r.topic, r.scheme_id,"
            " r.plan_type, r.effective_date, r.educational_source_id,"
            " r.educational_source_revision, r.documents_attempted_json,"
            " r.clarification_options_json, r.reason_code, r.retrieval_attempts,"
            " r.reviewer_revisions, r.generation, r.content_sha256,"
            " sc.official_url AS citation_url, sc.title AS citation_title,"
            " se.official_url AS educational_url, se.title AS educational_title"
            " FROM reply_drafts d JOIN reply_draft_revisions r"
            "   ON r.draft_id = d.draft_id AND r.revision = d.current_revision"
            " LEFT JOIN sources sc ON sc.source_id = r.citation_source_id"
            " LEFT JOIN sources se ON se.source_id = r.educational_source_id"
            " WHERE d.question_id = ?", (question_id,))
        if not rows:
            return None
        out = dict(rows[0])
        out["documents_attempted"] = json.loads(out.pop("documents_attempted_json"))
        out["clarification_options"] = json.loads(out.pop("clarification_options_json"))
        out["claims"] = [dict(r) for r in self._db.query(
            "SELECT position, sentence_index, chunk_id, source_id, source_revision, start_offset,"
            " end_offset FROM draft_claim_evidence WHERE draft_id = ? AND revision = ?"
            " ORDER BY position", (out["draft_id"], out["current_revision"]))]
        return out

    def reviews_for_draft(self, draft_id: str) -> list[dict[str, Any]]:
        out = []
        for r in self._db.query("SELECT * FROM reviewer_results WHERE draft_id = ?"
                                " ORDER BY revision, review_round", (draft_id,)):
            item = dict(r)
            item["remediation"] = json.loads(item.pop("remediation_json"))
            item["evidence_refs"] = json.loads(item.pop("evidence_refs_json"))
            item["findings"] = [dict(f) for f in self._db.query(
                "SELECT check_name, detail_code, severity, passed FROM reviewer_findings"
                " WHERE draft_id = ? AND revision = ? AND review_round = ?"
                " ORDER BY check_name, detail_code", (draft_id, r["revision"], r["review_round"]))]
            out.append(item)
        return out

    def runs_for_question(self, question_id: str) -> list[dict[str, Any]]:
        out = []
        for r in self._db.query("SELECT * FROM question_processing_runs WHERE question_id = ?"
                                " ORDER BY attempt", (question_id,)):
            item = dict(r)
            item["trace"] = json.loads(item.pop("trace_json"))
            out.append(item)
        return out

    # ------------------------------------------------------------------ weekly-loop preparation
    def eligible_occurrences(self, iso_week: str, *,
                             include_synthetic: bool = False) -> list[EligibleOccurrence]:
        """Genuine, processed question occurrences of one IST ISO week for frequency analysis.

        Privacy-rejected inputs were never stored; retries and duplicate submissions never
        created rows; ineligible categories (prompt injection, account-specific) are excluded at
        completion. Synthetic fixtures are excluded unless explicitly requested."""
        sql = ("SELECT occurrence_id, question_id, origin, received_at, iso_week, scheme_id,"
               " plan_type, topic, factual_intent, terminal_outcome FROM investor_questions"
               " WHERE iso_week = ? AND frequency_eligible = 1")
        if not include_synthetic:
            sql += " AND origin <> 'synthetic_fixture'"
        rows = self._db.query(sql + " ORDER BY received_at, question_id", (iso_week,))
        return [EligibleOccurrence(r["occurrence_id"], r["question_id"], r["origin"],
                                   parse_utc(r["received_at"]), r["iso_week"], r["scheme_id"],
                                   r["plan_type"], r["topic"], r["factual_intent"],
                                   r["terminal_outcome"]) for r in rows]
