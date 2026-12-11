"""Production human approval service (Phase 7).

The single authorized path for content decisions on investor drafts (factual, refusal,
clarification, insufficient-evidence), weekly pulses and canonical explainers:

* :meth:`ApprovalService.preview` — exact content, revision, hash, reviewer findings, citations,
  approval history, edit history, before/after diff, and the blocking reasons. It opens (or reuses)
  a **pending approval request** bound to the exact target, revision and SHA-256.
* :meth:`approve` / :meth:`reject` — an explicit decision by an *authenticated* operator on that
  exact request. The caller must echo the revision and hash it was shown; anything stale, expired,
  invalidated, mismatched or not pending is refused. Prerequisites are re-validated immediately
  before the decision; the decision and the artefact status change commit in one transaction.
* :meth:`edit_reply` / :meth:`edit_pulse` / :meth:`edit_explainer` — validated human edits that
  create a new immutable revision (DB triggers invalidate approvals of older revisions), record a
  ``revision_edits`` audit row, and return the artefact to awaiting approval.
* :meth:`withdraw` — an operator invalidates an approval (cascades to dependent authorizations).

There is no automatic approval, no "status=approved" input, and no client-supplied identity: every
method takes an :class:`AuthenticatedOperator` and re-checks its server-side session. Test operators
are refused unless the service was built for an isolated test/evaluation database, and always in
``APP_ENV=production``.
"""

from __future__ import annotations

import difflib
import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from groww_capstone.approvals.artifacts import (
    ArtifactSnapshot,
    explainer_revision,
    explainer_sources,
    pending_targets,
    pulse_revision,
    reply_payload_sha256,
    reply_revision,
    revision_contents,
    snapshot,
)
from groww_capstone.approvals.auth import AuthenticatedOperator, OperatorAuthenticator
from groww_capstone.approvals.binding import content_sha256
from groww_capstone.approvals.validation import (
    EditRejected,
    EvidenceEnvironment,
    approval_blockers,
    validate_explainer_edit,
    validate_pulse_edit,
    validate_reply_edit,
)
from groww_capstone.errors import ApprovalError
from groww_capstone.feedback.previews import render_explainer_content
from groww_capstone.logging import log_event
from groww_capstone.models.common import count_words, new_id
from groww_capstone.models.enums import TargetType
from groww_capstone.rag.canonical_reuse import APPROVAL_SERVICE_CHANNEL
from groww_capstone.storage.db import translate_integrity_error
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import isoformat_utc, parse_utc, utc_now

_log = logging.getLogger(__name__)

REJECTION_REASONS = frozenset({"inaccurate", "unsupported_claim", "off_policy", "tone",
                               "incomplete", "wrong_scheme_or_plan", "privacy_concern", "other"})
WITHDRAW_REASONS = frozenset({"operator_withdrawn", "source_changed", "destination_changed",
                              "content_concern"})
_PENDING = {"draft", "in_review"}
_EDITABLE = {
    TargetType.REPLY_DRAFT: {"draft", "in_review"},  # approved/rejected replies are final (DB)
    TargetType.WEEKLY_PULSE: {"draft", "in_review", "content_approved", "rejected"},
    TargetType.CANONICAL_EXPLAINER: {"draft", "in_review", "approved", "rejected"},
}


def _blocked(codes: list[str], message: str = "The approval is not valid for this action"
             ) -> ApprovalError:
    err = ApprovalError(f"{message}: " + ", ".join(sorted(set(codes))))
    err.codes = sorted(set(codes))  # type: ignore[attr-defined]
    return err


@dataclass
class ContentPreview:
    snapshot: ArtifactSnapshot
    approval_id: str | None
    request_expires_at: str | None
    blockers: list[str]
    approvals: list[dict[str, Any]] = field(default_factory=list)
    edits: list[dict[str, Any]] = field(default_factory=list)
    diff: str | None = None  # unified diff from the previous revision (None for revision 1)

    @property
    def approvable(self) -> bool:
        return not self.blockers and self.approval_id is not None


@dataclass
class EditOutcome:
    target_type: TargetType
    target_id: str
    from_revision: int
    to_revision: int
    before_sha256: str
    after_sha256: str
    invalidated_approvals: int
    diff: str
    approval_id: str  # the new pending approval request


class ApprovalService:
    def __init__(self, storage: Storage, authenticator: OperatorAuthenticator, *,
                 evidence: Callable[[], EvidenceEnvironment | None] = lambda: None,
                 allow_test_operators: bool = False, production: bool = False,
                 request_ttl: timedelta = timedelta(hours=168),
                 now: Callable[[], datetime] = utc_now) -> None:
        self.storage = storage
        self.db = storage.db
        self.auth = authenticator
        self._evidence = evidence
        self.allow_test_operators = allow_test_operators and not production
        self._request_ttl = request_ttl
        self._now = now

    @classmethod
    def from_settings(cls, settings: Any, storage: Storage,
                      evidence: Callable[[], EvidenceEnvironment | None] = lambda: None
                      ) -> ApprovalService:
        return cls(storage, OperatorAuthenticator.from_settings(settings, storage.db),
                   evidence=evidence, allow_test_operators=False,
                   production=settings.app_env.value == "production",
                   request_ttl=timedelta(hours=settings.approval_request_ttl_hours))

    # ------------------------------------------------------------------ operator checks
    def require_operator(self, op: AuthenticatedOperator) -> None:
        if not isinstance(op, AuthenticatedOperator):
            raise _blocked(["unauthenticated"])
        self.auth.require_active(op)
        if op.is_test and not self.allow_test_operators:
            raise _blocked(["test_operator_not_allowed"])

    # ------------------------------------------------------------------ reads
    def list_pending(self, op: AuthenticatedOperator) -> list[ArtifactSnapshot]:
        self.require_operator(op)
        return [s for t, tid in pending_targets(self.db)
                if (s := snapshot(self.db, t, tid)) is not None]

    def _snapshot(self, target_type: TargetType | str, target_id: str) -> ArtifactSnapshot:
        snap = snapshot(self.db, TargetType(target_type), target_id)
        if snap is None:
            raise _blocked(["unknown_target"])
        return snap

    def approvals_for(self, target_type: TargetType | str, target_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.query(
            "SELECT approval_id, approval_kind, action_type, content_revision, content_sha256,"
            " status, approver_id, approver_kind, decided_at, decided_via, decision_reason,"
            " invalidated_at, invalidation_reason, destination_label, payload_sha256,"
            " expires_at, created_at FROM approval_records WHERE target_type = ? AND"
            " target_id = ? ORDER BY created_at, approval_id",
            (TargetType(target_type).value, target_id))]

    def edits_for(self, target_type: TargetType | str, target_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.query(
            "SELECT * FROM revision_edits WHERE target_type = ? AND target_id = ?"
            " ORDER BY to_revision", (TargetType(target_type).value, target_id))]

    def revisions(self, target_type: TargetType | str, target_id: str) -> list[dict[str, Any]]:
        return revision_contents(self.db, target_type, target_id)

    def diff(self, target_type: TargetType | str, target_id: str, from_revision: int,
             to_revision: int) -> str:
        revs = {r["revision"]: r for r in self.revisions(target_type, target_id)}
        if from_revision not in revs or to_revision not in revs:
            raise _blocked(["unknown_revision"])
        return "".join(difflib.unified_diff(
            revs[from_revision]["content"].splitlines(keepends=True),
            revs[to_revision]["content"].splitlines(keepends=True),
            fromfile=f"revision {from_revision}", tofile=f"revision {to_revision}"))

    # ------------------------------------------------------------------ approval requests
    def _ensure_request(self, conn: sqlite3.Connection, snap: ArtifactSnapshot,
                        op: AuthenticatedOperator) -> tuple[str, str]:
        now = self._now()
        rows = conn.execute(
            "SELECT approval_id, content_sha256, expires_at FROM approval_records WHERE"
            " approval_kind = 'content_approval' AND target_type = ? AND target_id = ? AND"
            " content_revision = ? AND status = 'pending'",
            (snap.target_type.value, snap.target_id, snap.revision)).fetchall()
        for r in rows:
            if (r["content_sha256"] == snap.content_sha256 and r["expires_at"]
                    and parse_utc(r["expires_at"]) > now):
                return r["approval_id"], r["expires_at"]
            conn.execute("UPDATE approval_records SET status = 'invalidated', invalidated_at = ?,"
                         " invalidation_reason = ? WHERE approval_id = ?",
                         (isoformat_utc(now), "expired" if r["content_sha256"] ==
                          snap.content_sha256 else "content_hash_mismatch", r["approval_id"]))
        aid = new_id("apr")
        expires = isoformat_utc(now + self._request_ttl)
        conn.execute(
            "INSERT INTO approval_records (approval_id, approval_kind, action_type, target_type,"
            " target_id, content_revision, content_sha256, status, created_at, expires_at,"
            " requested_by) VALUES (?, 'content_approval', 'content_review', ?, ?, ?, ?,"
            " 'pending', ?, ?, ?)",
            (aid, snap.target_type.value, snap.target_id, snap.revision, snap.content_sha256,
             isoformat_utc(now), expires, op.approver_id))
        return aid, expires

    def preview(self, op: AuthenticatedOperator, target_type: TargetType | str, target_id: str
                ) -> ContentPreview:
        self.require_operator(op)
        snap = self._snapshot(target_type, target_id)
        blockers = approval_blockers(self.db, snap, self._evidence())
        aid = expires = None
        if snap.status in _PENDING and snap.integrity_ok:
            with self.db.transaction() as conn:
                aid, expires = self._ensure_request(conn, snap, op)
        elif snap.status not in _PENDING:
            blockers = [*blockers, f"status_{snap.status}"]
        diff = (self.diff(snap.target_type, snap.target_id, snap.revision - 1, snap.revision)
                if snap.revision > 1 else None)
        return ContentPreview(snapshot=snap, approval_id=aid, request_expires_at=expires,
                              blockers=blockers,
                              approvals=self.approvals_for(snap.target_type, snap.target_id),
                              edits=self.edits_for(snap.target_type, snap.target_id), diff=diff)

    # ------------------------------------------------------------------ decisions
    def _check_request(self, conn: sqlite3.Connection, snap: ArtifactSnapshot, approval_id: str,
                       expected_revision: int, expected_sha256: str) -> None:
        if expected_revision != snap.revision or expected_sha256 != snap.content_sha256:
            raise _blocked(["stale_preview"])
        r = conn.execute("SELECT * FROM approval_records WHERE approval_id = ?",
                         (approval_id,)).fetchone()
        if r is None:
            raise _blocked(["unknown_approval_request"])
        if (r["approval_kind"] != "content_approval" or r["target_type"] != snap.target_type.value
                or r["target_id"] != snap.target_id):
            raise _blocked(["approval_target_mismatch"])
        if r["content_revision"] != snap.revision:
            raise _blocked(["approval_revision_mismatch"])
        if r["content_sha256"] != snap.content_sha256:
            raise _blocked(["approval_hash_mismatch"])
        if r["status"] != "pending":
            raise _blocked([f"approval_{r['status']}"])
        if r["expires_at"] is None or parse_utc(r["expires_at"]) <= self._now():
            raise _blocked(["approval_request_expired"])
        current = self._current_hash(conn, snap.target_type, snap.target_id)
        if current != (snap.revision, snap.content_sha256):
            raise _blocked(["stale_preview"])

    @staticmethod
    def _current_hash(conn: sqlite3.Connection, t: TargetType, tid: str) -> tuple[int, str] | None:
        if t is TargetType.REPLY_DRAFT:
            r = conn.execute("SELECT r.revision, r.content_sha256 FROM reply_drafts d JOIN"
                             " reply_draft_revisions r ON r.draft_id = d.draft_id AND"
                             " r.revision = d.current_revision WHERE d.draft_id = ?",
                             (tid,)).fetchone()
        elif t is TargetType.WEEKLY_PULSE:
            r = conn.execute("SELECT revision, content_sha256 FROM weekly_pulses WHERE run_id = ?"
                             " ORDER BY revision DESC LIMIT 1", (tid,)).fetchone()
        else:
            r = conn.execute("SELECT revision, content_sha256 FROM canonical_explainers WHERE"
                             " explainer_id = ? ORDER BY revision DESC LIMIT 1", (tid,)).fetchone()
        return (r[0], r[1]) if r else None

    def _decide(self, conn: sqlite3.Connection, approval_id: str, status: str,
                op: AuthenticatedOperator, at: str, reason: str | None = None) -> None:
        cur = conn.execute(
            "UPDATE approval_records SET status = ?, approver_id = ?, decided_at = ?,"
            " decided_via = ?, approver_kind = ?, decision_session_id = ?, decision_reason = ?"
            " WHERE approval_id = ? AND status = 'pending'",
            (status, op.approver_id, at, APPROVAL_SERVICE_CHANNEL, op.kind, op.session_id, reason,
             approval_id))
        if cur.rowcount != 1:
            raise _blocked(["approval_not_pending"])

    def approve(self, op: AuthenticatedOperator, target_type: TargetType | str, target_id: str, *,
                approval_id: str, expected_revision: int, expected_sha256: str) -> str:
        """Approve exactly the previewed revision. Returns the approval ID."""
        self.require_operator(op)
        snap = self._snapshot(target_type, target_id)
        if snap.status not in _PENDING:
            raise _blocked([f"status_{snap.status}"])
        blockers = approval_blockers(self.db, snap, self._evidence())
        if blockers:
            raise _blocked(blockers, "The artefact cannot be approved")
        at = isoformat_utc(self._now())
        try:
            with self.db.transaction() as conn:
                self._check_request(conn, snap, approval_id, expected_revision, expected_sha256)
                self._decide(conn, approval_id, "approved", op, at)
                self._apply_status(conn, snap, "approve", at)
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None
        log_event(_log, "approval.decision", outcome="approved", approval_id=approval_id,
                  target_type=snap.target_type.value, revision=snap.revision,
                  operator_kind=op.kind)
        return approval_id

    def reject(self, op: AuthenticatedOperator, target_type: TargetType | str, target_id: str, *,
               approval_id: str, expected_revision: int, expected_sha256: str,
               reason_code: str) -> str:
        self.require_operator(op)
        if reason_code not in REJECTION_REASONS:
            raise _blocked(["invalid_rejection_reason"])
        snap = self._snapshot(target_type, target_id)
        if snap.status not in _PENDING:
            raise _blocked([f"status_{snap.status}"])
        at = isoformat_utc(self._now())
        try:
            with self.db.transaction() as conn:
                self._check_request(conn, snap, approval_id, expected_revision, expected_sha256)
                self._decide(conn, approval_id, "rejected", op, at, reason_code)
                self._apply_status(conn, snap, "reject", at)
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None
        log_event(_log, "approval.decision", outcome="rejected", approval_id=approval_id,
                  target_type=snap.target_type.value, revision=snap.revision,
                  operator_kind=op.kind, reason=reason_code)
        return approval_id

    def _apply_status(self, conn: sqlite3.Connection, snap: ArtifactSnapshot, decision: str,
                      at: str) -> None:
        t, tid, rev = snap.target_type, snap.target_id, snap.revision
        if t is TargetType.REPLY_DRAFT:
            status = "content_approved" if decision == "approve" else "rejected"
            cur = conn.execute("UPDATE reply_drafts SET status = ?, updated_at = ? WHERE"
                               " draft_id = ? AND current_revision = ? AND status IN"
                               " ('draft','in_review')", (status, at, tid, rev))
            conn.execute("UPDATE investor_questions SET status = ?, updated_at = ? WHERE"
                         " question_id = ?", ("approved" if decision == "approve" else "rejected",
                                              at, snap.meta["question_id"]))
        elif t is TargetType.WEEKLY_PULSE:
            status = "content_approved" if decision == "approve" else "rejected"
            cur = conn.execute("UPDATE weekly_pulses SET status = ? WHERE run_id = ? AND"
                               " revision = ? AND status IN ('draft','in_review')",
                               (status, tid, rev))
        else:
            if decision == "approve":
                topic = conn.execute("SELECT topic_key FROM canonical_explainers WHERE"
                                     " explainer_id = ? AND revision = ?", (tid, rev)).fetchone()[0]
                for old in conn.execute(
                        "SELECT explainer_id, revision FROM canonical_explainers WHERE"
                        " topic_key = ? AND status = 'approved' AND explainer_id <> ?",
                        (topic, tid)).fetchall():
                    conn.execute("UPDATE canonical_explainers SET status = 'superseded',"
                                 " approved_at = NULL WHERE explainer_id = ? AND revision = ?",
                                 (old[0], old[1]))
                    conn.execute(
                        "UPDATE approval_records SET status = 'invalidated', invalidated_at = ?,"
                        " invalidation_reason = 'superseded_by_newer_explainer' WHERE"
                        " target_type = 'canonical_explainer' AND target_id = ? AND"
                        " content_revision = ? AND status IN ('pending','approved')",
                        (at, old[0], old[1]))
                cur = conn.execute("UPDATE canonical_explainers SET status = 'approved',"
                                   " approved_at = ? WHERE explainer_id = ? AND revision = ? AND"
                                   " status IN ('draft','in_review')", (at, tid, rev))
            else:
                cur = conn.execute("UPDATE canonical_explainers SET status = 'rejected' WHERE"
                                   " explainer_id = ? AND revision = ? AND status IN"
                                   " ('draft','in_review')", (tid, rev))
        if cur.rowcount != 1:
            raise _blocked(["artifact_state_changed"])

    def withdraw(self, op: AuthenticatedOperator, approval_id: str, reason_code: str) -> None:
        """Invalidate an approval (content approvals cascade to their action authorizations).
        A withdrawn explainer approval also removes the explainer from the reusable library."""
        self.require_operator(op)
        if reason_code not in WITHDRAW_REASONS:
            raise _blocked(["invalid_withdraw_reason"])
        at = isoformat_utc(self._now())
        with self.db.transaction() as conn:
            r = conn.execute("SELECT * FROM approval_records WHERE approval_id = ?",
                             (approval_id,)).fetchone()
            if r is None or r["status"] not in ("pending", "approved"):
                raise _blocked(["approval_not_active"])
            conn.execute("UPDATE approval_records SET status = 'invalidated', invalidated_at = ?,"
                         " invalidation_reason = ? WHERE approval_id = ?",
                         (at, reason_code, approval_id))
            if (r["approval_kind"] == "content_approval" and r["status"] == "approved"
                    and r["target_type"] == "canonical_explainer"):
                conn.execute("UPDATE canonical_explainers SET status = 'in_review',"
                             " approved_at = NULL WHERE explainer_id = ? AND revision = ? AND"
                             " status = 'approved'", (r["target_id"], r["content_revision"]))
        log_event(_log, "approval.withdrawn", approval_id=approval_id, reason=reason_code,
                  operator_kind=op.kind)

    # ------------------------------------------------------------------ edits
    def _count_live(self, conn: sqlite3.Connection, t: TargetType, tid: str) -> int:
        return conn.execute("SELECT COUNT(*) FROM approval_records WHERE target_type = ? AND"
                            " target_id = ? AND status IN ('pending','approved')",
                            (t.value, tid)).fetchone()[0]

    def _finish_edit(self, conn: sqlite3.Connection, op: AuthenticatedOperator, t: TargetType,
                     tid: str, from_rev: int, before: str, after: str, live_before: int,
                     at: str, codes: str = "") -> tuple[int, str]:
        invalidated = live_before - self._count_live(conn, t, tid)
        conn.execute(
            "INSERT INTO revision_edits (edit_id, target_type, target_id, from_revision,"
            " to_revision, before_sha256, after_sha256, editor_id, editor_kind, session_id,"
            " validation_codes, invalidated_approvals, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (new_id("edt"), t.value, tid, from_rev, from_rev + 1, before, after, op.approver_id,
             op.kind, op.session_id, codes, invalidated, at))
        snap = snapshot(self.db, t, tid)
        assert snap is not None and snap.revision == from_rev + 1
        aid, _ = self._ensure_request(conn, snap, op)
        return invalidated, aid

    def _start_edit(self, op: AuthenticatedOperator, t: TargetType, tid: str,
                    expected_revision: int) -> ArtifactSnapshot:
        self.require_operator(op)
        snap = self._snapshot(t, tid)
        if snap.revision != expected_revision:
            raise _blocked(["stale_preview"])
        if snap.status not in _EDITABLE[t]:
            raise _blocked([f"not_editable_{snap.status}"])
        if not snap.integrity_ok:
            raise _blocked(["content_hash_mismatch"])
        return snap

    def _outcome(self, t: TargetType, tid: str, rev: int, before: str, after: str, inval: int,
                 aid: str, op: AuthenticatedOperator) -> EditOutcome:
        log_event(_log, "approval.edit", target_type=t.value, revision=rev + 1,
                  operator_kind=op.kind, count=inval)
        return EditOutcome(t, tid, rev, rev + 1, before, after, inval,
                           self.diff(t, tid, rev, rev + 1), aid)

    def edit_reply(self, op: AuthenticatedOperator, draft_id: str, new_body: str, *,
                   expected_revision: int) -> EditOutcome:
        t = TargetType.REPLY_DRAFT
        snap = self._start_edit(op, t, draft_id, expected_revision)
        view = reply_revision(self.db, draft_id)
        assert view is not None
        q = self.db.query("SELECT scope_category, factual_intent FROM investor_questions WHERE"
                          " question_id = ?", (view["question_id"],))[0]
        view["factual_intent"] = q["factual_intent"]
        res = validate_reply_edit(view, new_body, self._evidence(),
                                  scope_category=q["scope_category"])
        last_updated = res.sources_last_updated or view["sources_last_updated"]
        after = reply_payload_sha256(view["kind"], res.body, citation_url=view["citation_url"],
                                     citation_revision=view["citation_source_revision"],
                                     sources_last_updated=last_updated,
                                     educational_url=view["educational_url"])
        rev, at = snap.revision, isoformat_utc(self._now())
        prev = dict(self.db.query("SELECT * FROM reply_draft_revisions WHERE draft_id = ? AND"
                                  " revision = ?", (draft_id, rev))[0])
        prev.update(revision=rev + 1, author="human", body=res.body, content_sha256=after,
                    created_at=at, sources_last_updated=last_updated, generation="human_edit")
        cols = list(prev)
        try:
            with self.db.transaction() as conn:
                live = self._count_live(conn, t, draft_id)
                conn.execute(f"INSERT INTO reply_draft_revisions ({','.join(cols)}) VALUES"
                             f" ({','.join('?' for _ in cols)})", [prev[c] for c in cols])
                for pos, c in enumerate(res.claims, start=1):
                    conn.execute(
                        "INSERT INTO draft_claim_evidence (draft_id, revision, position,"
                        " sentence_index, chunk_id, source_id, source_revision, start_offset,"
                        " end_offset) VALUES (?,?,?,?,?,?,?,?,?)",
                        (draft_id, rev + 1, pos, c["sentence_index"], c["chunk_id"],
                         c["source_id"], c["source_revision"], c["start"], c["end"]))
                self._record_reply_review(conn, draft_id, rev + 1, res.review, at)
                cur = conn.execute(
                    "UPDATE reply_drafts SET current_revision = ?, status = 'in_review',"
                    " reviewer_verdict = 'pass', updated_at = ? WHERE draft_id = ? AND"
                    " current_revision = ? AND status IN ('draft','in_review')",
                    (rev + 1, at, draft_id, rev))
                if cur.rowcount != 1:
                    raise _blocked(["artifact_state_changed"])
                inval, aid = self._finish_edit(conn, op, t, draft_id, rev, snap.content_sha256,
                                               after, live, at)
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None
        return self._outcome(t, draft_id, rev, snap.content_sha256, after, inval, aid, op)

    @staticmethod
    def _record_reply_review(conn: sqlite3.Connection, draft_id: str, revision: int,
                             review: Any, at: str) -> None:
        if review is not None:  # factual: the full independent compliance reviewer
            statuses = (review.grounding_status.value, review.responsiveness_status.value,
                        review.citation_status.value, review.compliance_status.value,
                        review.privacy_status.value)
            version, refs = review.reviewer_version, list(review.evidence_refs)
            findings = [(f.check.value, f.code, f.severity.value, f.passed)
                        for f in review.findings]
        else:  # refusal / clarification / fallback: deterministic human-edit checks
            statuses = ("not_applicable", "not_applicable", "pass", "pass", "pass")
            version, refs, findings = "human-edit-validator-v1", [], []
        conn.execute(
            "INSERT INTO reviewer_results (draft_id, revision, review_round, verdict,"
            " grounding_status, responsiveness_status, citation_status, compliance_status,"
            " privacy_status, remediation_json, evidence_refs_json, llm_opinion,"
            " reviewer_version, created_at) VALUES (?,?,1,'pass',?,?,?,?,?,'[]',?,"
            " 'not_used',?,?)", (draft_id, revision, *statuses, json.dumps(refs), version, at))
        for check, code, severity, passed in findings:
            conn.execute(
                "INSERT INTO reviewer_findings (finding_id, draft_id, revision, check_name,"
                " passed, severity, detail_code, created_at, review_round)"
                " VALUES (?,?,?,?,?,?,?,?,1)",
                (new_id("fnd"), draft_id, revision, check, int(passed), severity, code, at))

    def edit_pulse(self, op: AuthenticatedOperator, run_id: str, new_body: str, *,
                   expected_revision: int) -> EditOutcome:
        t = TargetType.WEEKLY_PULSE
        snap = self._start_edit(op, t, run_id, expected_revision)
        p = pulse_revision(self.db, run_id)
        body, texts = validate_pulse_edit(p["body_markdown"], new_body)
        after = content_sha256(body)
        rev, at = snap.revision, isoformat_utc(self._now())
        new_pid = new_id("pul")
        try:
            with self.db.transaction() as conn:
                live = self._count_live(conn, t, run_id)
                conn.execute(
                    "INSERT INTO weekly_pulses (pulse_id, run_id, revision, status, author,"
                    " body_markdown, word_count, content_sha256, created_at, structured_json,"
                    " reviewer_verdict, generation, edited_by) VALUES"
                    " (?,?,?,'in_review','human',?,?,?,?,?,'pass','human_edit',?)",
                    (new_pid, run_id, rev + 1, body, count_words(body), after, at,
                     p["structured_json"], op.approver_id))
                conn.execute(
                    "INSERT INTO pulse_quotes (pulse_id, position, review_id, quote_text, theme_id,"
                    " start_offset, end_offset, review_text_sha256) SELECT ?, position, review_id,"
                    " quote_text, theme_id, start_offset, end_offset, review_text_sha256 FROM"
                    " pulse_quotes WHERE pulse_id = ?", (new_pid, p["pulse_id"]))
                for a in conn.execute("SELECT * FROM pulse_action_ideas WHERE pulse_id = ?"
                                      " ORDER BY position", (p["pulse_id"],)).fetchall():
                    conn.execute(
                        "INSERT INTO pulse_action_ideas (pulse_id, position, theme_id, idea_text,"
                        " evidence_review_ids_json, action_key) VALUES (?,?,?,?,?,?)",
                        (new_pid, a["position"], a["theme_id"], texts[a["position"] - 1],
                         a["evidence_review_ids_json"], a["action_key"]))
                conn.execute(
                    "INSERT INTO weekly_reviewer_findings (finding_id, run_id, artifact, revision,"
                    " check_name, passed, severity, code, created_at) VALUES"
                    " (?,?,'pulse',?,'human_edit_validation',1,'blocking','human_edit_validated',?)",
                    (new_id("wfd"), run_id, rev + 1, at))
                conn.execute("UPDATE weekly_pulses SET status = 'superseded' WHERE run_id = ? AND"
                             " revision <= ? AND status <> 'superseded'", (run_id, rev))
                inval, aid = self._finish_edit(conn, op, t, run_id, rev, snap.content_sha256,
                                               after, live, at)
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None
        return self._outcome(t, run_id, rev, snap.content_sha256, after, inval, aid, op)

    def edit_explainer(self, op: AuthenticatedOperator, explainer_id: str, bullets: list[str],
                       *, expected_revision: int, title: str | None = None) -> EditOutcome:
        t = TargetType.CANONICAL_EXPLAINER
        snap = self._start_edit(op, t, explainer_id, expected_revision)
        row = explainer_revision(self.db, explainer_id)
        srcs = explainer_sources(self.db, explainer_id, row["revision"])
        res = validate_explainer_edit(row, srcs, title, bullets, self._evidence())
        content = render_explainer_content(res.title, res.bullets, srcs)
        after = content_sha256(content)
        rev, at = snap.revision, isoformat_utc(self._now())
        new = dict(row)
        new.update(revision=rev + 1, status="in_review", title=res.title,
                   bullets_json=json.dumps(res.bullets), bullet_count=len(res.bullets),
                   content_sha256=after, approved_at=None, created_at=at, generation="human_edit",
                   reviewer_verdict="pass", author="human")
        cols = list(new)
        try:
            with self.db.transaction() as conn:
                live = self._count_live(conn, t, explainer_id)
                conn.execute("UPDATE canonical_explainers SET status = 'superseded',"
                             " approved_at = NULL WHERE explainer_id = ? AND revision <= ? AND"
                             " status <> 'superseded'", (explainer_id, rev))
                conn.execute(f"INSERT INTO canonical_explainers ({','.join(cols)}) VALUES"
                             f" ({','.join('?' for _ in cols)})", [new[c] for c in cols])
                for s in srcs:
                    conn.execute(
                        "INSERT INTO explainer_sources (explainer_id, revision, position,"
                        " source_id, source_revision_id, source_revision, official_url,"
                        " last_checked_at) VALUES (?,?,?,?,?,?,?,?)",
                        (explainer_id, rev + 1, s["position"], s["source_id"],
                         s["source_revision_id"], s["source_revision"], s["official_url"],
                         s["last_checked_at"]))
                for c in res.claims:
                    conn.execute(
                        "INSERT INTO explainer_claims (explainer_id, revision, bullet_index,"
                        " chunk_id, source_id, source_revision, start_offset, end_offset)"
                        " VALUES (?,?,?,?,?,?,?,?)",
                        (explainer_id, rev + 1, c["bullet_index"], c["chunk_id"], c["source_id"],
                         c["source_revision"], c["start"], c["end"]))
                inval, aid = self._finish_edit(conn, op, t, explainer_id, rev,
                                               snap.content_sha256, after, live, at)
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None
        return self._outcome(t, explainer_id, rev, snap.content_sha256, after, inval, aid, op)


__all__ = ["ApprovalService", "ContentPreview", "EditOutcome", "EditRejected",
           "REJECTION_REASONS"]
