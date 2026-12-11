"""Terminal candidate → persisted reply draft (Phase 4).

The draft is always created with status ``in_review`` (awaiting human review). Creating a draft
never triggers MCP, Google Docs, Gmail, or any other delivery — reply drafts are not even a valid
target for an external action (``ApprovalAction`` forbids it).

Customer-facing text and the internal routing note are separate fields. The customer-facing
rendering is :func:`customer_text`; the routing note is never part of it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from groww_capstone.investor.models import InvestorRun, ReviewerResult
from groww_capstone.models.common import new_id
from groww_capstone.models.domain import (
    ClarificationReplyDraft,
    EvidenceReference,
    FactualReplyDraft,
    InsufficientEvidenceReply,
    RefusalReplyDraft,
    ReplyDraft,
)
from groww_capstone.models.enums import DraftStatus, QuestionIntent, ReplyKind
from groww_capstone.rag.models import (
    ClarificationResult,
    EvidenceRef,
    FactualDraftCandidate,
    InsufficientEvidenceResult,
    RefusalResult,
)
from groww_capstone.storage.investor_queue import ReviewRecordRow
from groww_capstone.storage.repositories import ClaimRef, DraftRevisionMeta

FOOTER_PREFIX = "Last updated from sources:"


def _ref(link: EvidenceRef | None) -> EvidenceReference | None:
    if link is None:
        return None
    return EvidenceReference(source_id=link.source_id, source_revision=link.source_revision,
                             official_url=link.official_url, title=link.title)


def routing_note(run: InvestorRun) -> str:
    """Internal note for the support team (codes only). Never customer-facing."""
    t = run.terminal
    last = run.final_review
    return (f"{t.routing_note}|route:{run.decision.route.value}|facet:{run.decision.facet}"
            f"|review:{last.verdict.value}|retrievals:{run.retrieval_attempts}"
            f"|reviewer_revisions:{run.reviewer_revisions}")[:500]


def build_draft(question_id: str, run: InvestorRun, *, now: datetime,
                processing_run_id: str) -> tuple[ReplyDraft, DraftRevisionMeta]:
    t = run.terminal
    draft_id = new_id("dft")
    note = routing_note(run)
    common: dict[str, Any] = {"draft_id": draft_id, "question_id": question_id, "revision": 1,
                              "status": DraftStatus.IN_REVIEW, "routing_note": note,
                              "created_at": now}
    claims: tuple[ClaimRef, ...] = ()
    educational = None
    effective = None
    if isinstance(t, FactualDraftCandidate):
        draft: ReplyDraft = FactualReplyDraft(
            **common, body=t.body, citation=_ref(t.citation),  # type: ignore[arg-type]
            sources_last_updated=t.sources_last_checked)
        claims = tuple(ClaimRef(c.sentence_index, c.chunk_id, c.source_id,
                                t.citation.source_revision, c.start, c.end) for c in t.claims)
        effective = t.effective_date
    elif isinstance(t, RefusalResult):
        intent = t.intent if t.intent is not QuestionIntent.FACTUAL else QuestionIntent.OUT_OF_SCOPE
        draft = RefusalReplyDraft(**common, body=t.message, refused_intent=intent,
                                  educational_link=_ref(t.educational_link))
    elif isinstance(t, ClarificationResult):
        draft = ClarificationReplyDraft(**common, body=t.message, reason_code=t.reason_code,
                                        options=t.options)
    elif isinstance(t, InsufficientEvidenceResult):
        draft = InsufficientEvidenceReply(**common, body=t.message,
                                          documents_searched=t.documents_attempted,
                                          retrieval_attempts=t.retrieval_attempts)
        educational = _ref(t.educational_link)
    else:  # canonical match never becomes a terminal in Phase 4 (the reviewer blocks it)
        raise ValueError("unsupported terminal candidate")
    meta = DraftRevisionMeta(
        topic=run.decision.topic.value, scheme_id=run.decision.scheme_id,
        plan_type=run.decision.plan.value if run.decision.plan else None,
        effective_date=effective, educational=educational,
        reason_code=getattr(t, "reason_code", None) or getattr(t, "category", None),
        retrieval_attempts=min(run.retrieval_attempts, 4),
        reviewer_revisions=run.reviewer_revisions, generation=run.generation,
        processing_run_id=processing_run_id, reviewer_verdict=run.final_review.verdict.value,
        claims=claims)
    return draft, meta


def review_rows(reviews: list[ReviewerResult]) -> tuple[ReviewRecordRow, ...]:
    return tuple(ReviewRecordRow(
        review_round=i, verdict=r.verdict.value, grounding_status=r.grounding_status.value,
        responsiveness_status=r.responsiveness_status.value,
        citation_status=r.citation_status.value, compliance_status=r.compliance_status.value,
        privacy_status=r.privacy_status.value, remediation=tuple(r.remediation),
        evidence_refs=tuple(r.evidence_refs), llm_opinion=r.llm_opinion,
        reviewer_version=r.reviewer_version,
        findings=tuple((f.check.value, f.code, f.severity.value, f.passed) for f in r.findings),
    ) for i, r in enumerate(reviews, start=1))


def customer_text(view: dict[str, Any]) -> str:
    """Render the customer-facing text of a stored draft view. The routing note is excluded."""
    body = view["body"]
    kind = ReplyKind(view["kind"])
    if kind is ReplyKind.FACTUAL:
        return (f"{body}\n\nSource: {view['citation_url']}\n"
                f"{FOOTER_PREFIX} {view['sources_last_updated']}")
    link = view.get("educational_url")
    if link and kind in (ReplyKind.REFUSAL, ReplyKind.INSUFFICIENT_EVIDENCE):
        return f"{body}\n\nOfficial educational page: {link}"
    return body
