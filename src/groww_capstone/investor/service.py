"""Investor question intake and processing service (Phase 4).

* :meth:`InvestorQueueService.submit` — the privacy boundary for questions. Raw input is guarded
  *before* anything is persisted; a rejected input is never stored, logged, or echoed (the result
  carries category counts only). Accepted questions get an opaque ID, a UTC timestamp, the
  Asia/Kolkata ISO week, an explicit origin, and enter the queue as ``pending``.
* :meth:`process_question` / :meth:`process_pending` — claim with a lease, run the three-agent
  graph, persist the draft atomically. Provider errors are absorbed inside the agents
  (deterministic fallbacks). Any other failure releases the question for a bounded retry; when
  attempts are exhausted the question still gets an explicit fallback draft (status ``failed``)
  so nothing is left without a reply and nothing stays in ``processing``.

Every terminal draft awaits human review. Nothing here approves, edits, or delivers anything.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError

from groww_capstone.errors import AmbiguousContentError, PrivacyViolationError
from groww_capstone.investor.drafts import build_draft, review_rows
from groww_capstone.investor.graph import InvestorContext, run_investor_graph
from groww_capstone.llm.client import StructuredLlmClient
from groww_capstone.logging import log_event
from groww_capstone.models.common import new_id, sha256_text
from groww_capstone.models.domain import InsufficientEvidenceReply, InvestorQuestion
from groww_capstone.models.enums import DraftStatus, QuestionOrigin, QuestionStatus, ReplyKind
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.rag.messages import fallback_message
from groww_capstone.storage.investor_queue import (
    Claim,
    CompletionRecord,
    LeaseLostError,
    SqliteInvestorQueueRepository,
)
from groww_capstone.storage.repositories import DraftRevisionMeta
from groww_capstone.timeutils import iso_week_label, to_ist, utc_now

_log = logging.getLogger(__name__)
MAX_PROCESSING_ATTEMPTS = 3
LEASE_SECONDS = 300
DOUBLE_SUBMIT_WINDOW_SECONDS = 600
#: Scope categories that are not genuine repeated *questions* for the weekly pulse.
NOT_FREQUENCY_ELIGIBLE = frozenset({"prompt_injection", "account_specific"})


@dataclass(frozen=True)
class SubmissionResult:
    accepted: bool
    question_id: str | None = None
    created: bool = False
    was_redacted: bool = False
    rejection_code: str | None = None
    categories: dict[str, int] | None = None

    @property
    def public_message(self) -> str:
        if self.accepted:
            return ("Question received. It will be answered from official sources and reviewed "
                    "by a person before any reply is sent.")
        if self.rejection_code == "invalid_question":
            return "Please enter a question between 3 and 2000 characters."
        return ("This question could not be accepted because it appears to contain personal "
                "identifiers. Please remove account numbers, PAN, Aadhaar, phone numbers, OTPs, "
                "or similar details and ask again.")


@dataclass(frozen=True)
class ProcessOutcome:
    question_id: str
    status: str  # completed | failed_fallback | retry_scheduled | skipped | lease_lost
    draft_id: str | None = None
    terminal_outcome: str | None = None
    error_code: str | None = None


def submission_key(*, idempotency_key: str | None, client_token: str | None, text: str,
                   now: datetime) -> str | None:
    """Opaque key that makes an accidental resubmission return the existing question.

    * an explicit idempotency key (CLI, API) identifies one submission;
    * otherwise a per-session client token + the sanitized-text hash + a 10-minute bucket catches
      double clicks without merging genuine repeats from other sessions or later times.
    Without either, every submission is a separate occurrence."""
    if idempotency_key:
        return sha256_text("idem\x1f" + idempotency_key)
    if client_token:
        bucket = int(now.timestamp()) // DOUBLE_SUBMIT_WINDOW_SECONDS
        return sha256_text(f"sess\x1f{client_token}\x1f{sha256_text(text.casefold())}\x1f{bucket}")
    return None


class InvestorQueueService:
    def __init__(self, queue: SqliteInvestorQueueRepository, *,
                 context_factory: Callable[[], InvestorContext],
                 llm_factory: Callable[[], StructuredLlmClient | None] = lambda: None,
                 worker_id: str | None = None, now: Callable[[], datetime] = utc_now,
                 max_attempts: int = MAX_PROCESSING_ATTEMPTS,
                 lease_seconds: int = LEASE_SECONDS) -> None:
        self.queue = queue
        self._context_factory = context_factory
        self._llm_factory = llm_factory
        self.worker_id = worker_id or new_id("wrk")
        self._now = now
        self.max_attempts = max_attempts
        self.lease_seconds = lease_seconds

    # ------------------------------------------------------------------ intake
    def submit(self, raw_text: object, origin: QuestionOrigin, *,
               idempotency_key: str | None = None, client_token: str | None = None
               ) -> SubmissionResult:
        try:
            sanitized = guard_investor_question(raw_text)  # BEFORE any persistence
        except (PrivacyViolationError, AmbiguousContentError) as exc:
            cats = exc.details.get("categories", {}) if isinstance(exc.details, dict) else {}
            log_event(_log, "investor.submission_rejected", reason="privacy",
                      categories=",".join(sorted(cats)) or "none")
            return SubmissionResult(False, rejection_code="privacy_rejected",
                                    categories=dict(cats))
        now = self._now()
        try:
            question = InvestorQuestion(
                question_id=new_id("qst"), text=sanitized.value.strip(), origin=origin,
                was_redacted=sanitized.was_redacted,
                redaction_counts=sanitized.report.as_safe_dict(), received_at=now,
                iso_week=iso_week_label(to_ist(now).date()))
        except ValidationError:
            return SubmissionResult(False, rejection_code="invalid_question")
        key = submission_key(idempotency_key=idempotency_key, client_token=client_token,
                             text=question.text, now=now)
        qid, created = self.queue.submit(question, key)
        log_event(_log, "investor.submitted", question_id=qid,
                  outcome="created" if created else "duplicate_submission",
                  iso_week=question.iso_week)
        return SubmissionResult(True, qid, created, sanitized.was_redacted)

    # ------------------------------------------------------------------ processing
    def recover(self) -> list[str]:
        ids = self.queue.recover_abandoned(self._now())
        if ids:
            log_event(_log, "investor.leases_recovered", count=len(ids))
        return ids

    def process_pending(self, limit: int = 20) -> list[ProcessOutcome]:
        self.recover()
        out: list[ProcessOutcome] = []
        for _ in range(limit):
            qid = self.queue.next_pending()
            if qid is None:
                break
            out.append(self.process_question(qid))
        return out

    def process_question(self, question_id: str) -> ProcessOutcome:
        now = self._now()
        claim = self.queue.claim(question_id, self.worker_id, now, self.lease_seconds)
        if claim is None:  # not pending: processed, decided, or another worker has it
            return ProcessOutcome(question_id, "skipped", error_code="not_pending")
        question = self.queue.get(question_id)
        assert question is not None
        if claim.attempt > self.max_attempts:
            return self._fail_with_fallback(claim, "attempts_exhausted")
        try:
            sanitized = guard_investor_question(question.text)  # stored text is re-validated
            ctx = self._context_factory()
            ctx.llm = self._llm_factory()  # one budgeted client per question run, all agents
            run = run_investor_graph(question_id, sanitized, ctx)
            draft, meta = build_draft(question_id, run, now=self._now(),
                                      processing_run_id=claim.run_id)
        except Exception as exc:  # noqa: BLE001 - never leave a question in processing
            code = f"error_{type(exc).__name__.lower()}"[:60]
            log_event(_log, "investor.processing_failed", question_id=question_id,
                      error_type=type(exc).__name__, attempt=claim.attempt)
            if claim.attempt >= self.max_attempts:
                return self._fail_with_fallback(claim, code)
            try:
                self.queue.release_for_retry(claim, code, self._now())
            except LeaseLostError:
                return ProcessOutcome(question_id, "lease_lost")
            return ProcessOutcome(question_id, "retry_scheduled", error_code=code)

        d = run.decision
        record = CompletionRecord(
            draft=draft, meta=meta, reviews=review_rows(run.reviews),
            terminal_outcome=ReplyKind(run.terminal.kind),
            final_status=QuestionStatus.AWAITING_HUMAN_REVIEW, intent=d.intent.value,
            scheme_id=d.scheme_id,
            scheme_name=(ctx.rag.registry.scheme(d.scheme_id).display_name  # type: ignore[union-attr]
                         if d.scheme_id and ctx.rag.registry.scheme(d.scheme_id) else None),
            plan_type=d.plan.value if d.plan else None, topic=d.topic.value,
            factual_intent=d.facet, frequency_eligible=d.category not in NOT_FREQUENCY_ELIGIBLE,
            retrieval_attempts=run.retrieval_attempts, reviewer_revisions=run.reviewer_revisions,
            llm_requests=run.llm_requests,
            trace=tuple(e.model_dump(mode="json") for e in run.trace),
            error_code=run.error_codes[0] if run.error_codes else None,
            scope_category=d.category, route=d.route.value,
            canonical_lookups=tuple(run.canonical_lookups))
        try:
            draft_id = self.queue.complete(claim, record, self._now())
        except LeaseLostError:
            return ProcessOutcome(question_id, "lease_lost")
        except Exception as exc:  # noqa: BLE001 - the atomic write rolled back; retry, bounded
            code = f"store_{type(exc).__name__.lower()}"[:60]
            log_event(_log, "investor.persist_failed", question_id=question_id,
                      error_type=type(exc).__name__, attempt=claim.attempt)
            if claim.attempt >= self.max_attempts:
                return self._fail_with_fallback(claim, code)
            try:
                self.queue.release_for_retry(claim, code, self._now())
            except LeaseLostError:
                return ProcessOutcome(question_id, "lease_lost")
            return ProcessOutcome(question_id, "retry_scheduled", error_code=code)
        log_event(_log, "investor.processed", question_id=question_id, draft_id=draft_id,
                  outcome=run.terminal.kind, attempt=claim.attempt)
        return ProcessOutcome(question_id, "completed", draft_id, run.terminal.kind)

    def _fail_with_fallback(self, claim: Claim, code: str) -> ProcessOutcome:
        """Attempts exhausted: an explicit, code-owned fallback draft for human review."""
        now = self._now()
        draft = InsufficientEvidenceReply(
            draft_id=new_id("dft"), question_id=claim.question_id, revision=1,
            status=DraftStatus.IN_REVIEW, body=fallback_message("processing_failed", [], False),
            routing_note=f"insufficient_evidence:processing_failed|error:{code}"[:500],
            documents_searched=[], retrieval_attempts=0, created_at=now)
        record = CompletionRecord(
            draft=draft, meta=DraftRevisionMeta(reason_code="processing_failed",
                                                generation="code_owned",
                                                processing_run_id=claim.run_id),
            reviews=(), terminal_outcome=ReplyKind.INSUFFICIENT_EVIDENCE,
            final_status=QuestionStatus.FAILED, intent=None, scheme_id=None, scheme_name=None,
            plan_type=None, topic=None, factual_intent=None, frequency_eligible=False,
            retrieval_attempts=0, reviewer_revisions=0, llm_requests=0, trace=(),
            error_code=code)
        try:
            draft_id = self.queue.complete(claim, record, now)
        except LeaseLostError:
            return ProcessOutcome(claim.question_id, "lease_lost")
        return ProcessOutcome(claim.question_id, "failed_fallback", draft_id,
                              ReplyKind.INSUFFICIENT_EVIDENCE.value, code)
