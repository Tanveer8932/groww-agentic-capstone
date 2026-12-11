"""Typed contracts of the investor-response loop (Phase 4).

* :class:`OrchestratorDecision` — Agent 1's structured routing decision.
* :class:`ReviewerResult` — Agent 3's structured verdict (safe finding codes only).
* :class:`InvestorGraphState` — the LangGraph state. Every field is a validated, privacy-safe value:
  the sanitized question, codes, IDs, scores, and code-owned or evidence-verbatim draft text. It
  never holds raw input, prompts, provider payloads, raw model output, or model reasoning.
* :class:`InvestorRun` — the validated result of one graph execution.
"""

from __future__ import annotations

import operator
from enum import StrEnum
from typing import Annotated, Any, Literal, TypedDict

from pydantic import Field

from groww_capstone.models.common import CapstoneModel, SafeToken
from groww_capstone.models.enums import (
    CheckStatus,
    FactTopic,
    FindingSeverity,
    PlanType,
    QuestionIntent,
    ReviewerCheck,
    ReviewerVerdict,
)
from groww_capstone.rag.models import RagResult

ChunkId = Annotated[str, Field(pattern=r"^chk_[a-z]{8,64}$")]
REVIEWER_VERSION = "reviewer-1"
#: Reviewer-driven regenerations allowed per question (default 1; never nested in retrieval).
MAX_REVIEWER_REVISIONS = 1
#: Review rounds that can exist for one question: first candidate, regenerated candidate,
#: and the code-owned terminal fallback/refusal that follows a failed review.
MAX_REVIEW_ROUNDS = 3


class InvestorRoute(StrEnum):
    RAG = "rag"  # factual question -> Agentic RAG agent
    REFUSE = "refuse"  # deterministic compliance refusal
    CLARIFY = "clarify"  # ambiguous scheme or plan
    UNSUPPORTED = "unsupported"  # topic no registered official source covers
    UNAVAILABLE = "unavailable"  # knowledge source (index) not available


class OrchestratorDecision(CapstoneModel):
    route: InvestorRoute
    category: SafeToken  # rag.scope.ScopeCategory value
    reason_code: SafeToken
    intent: QuestionIntent
    topic: FactTopic
    facet: SafeToken  # normalized factual intent, e.g. "minimum_investment.sip"
    scheme_id: SafeToken | None = None
    scheme_ids: list[SafeToken] = Field(default_factory=list)
    plan: PlanType | None = None
    scheme_required: bool = False
    plan_required: bool = False
    #: The optional LLM may only propose a topic for an otherwise-unrecognised factual question.
    llm_topic_hint: Literal["not_used", "accepted", "rejected", "unavailable"] = "not_used"


class ReviewFinding(CapstoneModel):
    check: ReviewerCheck
    code: SafeToken
    severity: FindingSeverity = FindingSeverity.BLOCKING
    passed: bool = False


class ReviewerResult(CapstoneModel):
    verdict: ReviewerVerdict
    findings: list[ReviewFinding] = Field(default_factory=list)
    grounding_status: CheckStatus
    responsiveness_status: CheckStatus
    citation_status: CheckStatus
    compliance_status: CheckStatus
    privacy_status: CheckStatus
    #: Safe references to the evidence the reviewer checked (chunk IDs).
    evidence_refs: list[ChunkId] = Field(default_factory=list)
    #: What a regeneration must fix (codes).
    remediation: list[SafeToken] = Field(default_factory=list)
    #: Chunks whose use the reviewer rejected (excluded from a regeneration).
    rejected_chunk_ids: list[ChunkId] = Field(default_factory=list)
    llm_opinion: Literal["not_used", "agree", "concern", "unavailable"] = "not_used"
    reviewer_version: str = REVIEWER_VERSION

    @property
    def blocking_codes(self) -> list[str]:
        return sorted({f.code for f in self.findings
                       if not f.passed and f.severity is FindingSeverity.BLOCKING})


class InvestorStage(StrEnum):
    INTAKE = "intake"
    ORCHESTRATE = "orchestrate"
    RAG_AGENT = "rag_agent"
    REFUSE = "refuse"
    CLARIFY = "clarify"
    UNSUPPORTED = "unsupported"
    REVIEW = "review"
    REGENERATE = "regenerate"
    FALLBACK = "fallback"
    FINALIZE = "finalize"


class StageEvent(CapstoneModel):
    """Observable decision summary: stage, decision code, counts, IDs. No text, no reasoning."""

    stage: InvestorStage
    decision: SafeToken
    codes: list[SafeToken] = Field(default_factory=list)
    retrieval_attempts: Annotated[int, Field(ge=0, le=8)] = 0
    reviewer_revisions: Annotated[int, Field(ge=0, le=2)] = 0
    llm_requests: Annotated[int, Field(ge=0, le=50)] = 0
    source_ids: list[SafeToken] = Field(default_factory=list)
    chunk_ids: list[ChunkId] = Field(default_factory=list)


class InvestorGraphState(TypedDict, total=False):
    question_id: str
    question: str  # sanitized text (passed guard_investor_question)
    decision: dict[str, Any]  # OrchestratorDecision
    retrieval_plan: dict[str, Any] | None  # rag.models.RetrievalPlan of the last RAG run
    candidate: dict[str, Any]  # rag.models.RagResult (unapproved)
    candidate_origin: str  # rag_agent | code_owned
    evidence_chunk_ids: list[str]
    searched_source_ids: list[str]
    reviews: list[dict[str, Any]]  # ReviewerResult per round
    retrieval_attempts: int
    reviewer_revisions: int
    llm_requests: int
    error_codes: list[str]
    fallback_reason: str | None
    terminal: dict[str, Any] | None
    canonical_lookups: list[dict[str, Any]]  # Phase 6: reuse decisions (codes and IDs only)
    trace: Annotated[list[dict[str, Any]], operator.add]


class InvestorRun(CapstoneModel):
    """Validated outcome of one investor-graph execution (still an unapproved candidate)."""

    question_id: SafeToken
    decision: OrchestratorDecision
    terminal: RagResult
    reviews: Annotated[list[ReviewerResult], Field(min_length=1, max_length=MAX_REVIEW_ROUNDS)]
    retrieval_attempts: Annotated[int, Field(ge=0, le=8)]
    reviewer_revisions: Annotated[int, Field(ge=0, le=MAX_REVIEWER_REVISIONS)]
    llm_requests: Annotated[int, Field(ge=0, le=50)]
    evidence_chunk_ids: list[ChunkId] = Field(default_factory=list)
    searched_source_ids: list[SafeToken] = Field(default_factory=list)
    error_codes: list[SafeToken] = Field(default_factory=list)
    trace: list[StageEvent]
    generation: SafeToken = "code_owned"
    #: Phase 6: canonical reuse decisions made by the RAG agent (codes, IDs, counts only).
    canonical_lookups: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def final_review(self) -> ReviewerResult:
        return self.reviews[-1]
