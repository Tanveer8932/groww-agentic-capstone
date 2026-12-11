"""Typed Agentic RAG artefacts: retrieval plan, evidence grades, trace events, results (Phase 3).

Results are *internal draft candidates*, not approved or delivered replies. Factual, refusal,
clarification, insufficient-evidence, and canonical-match results are separate types so nothing has
to invent a citation or a fact to satisfy a schema. Phase 4 converts them into reply drafts and the
independent compliance reviewer revalidates them.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, TypeAdapter, field_validator, model_validator

from groww_capstone.models.common import (
    CapstoneModel,
    SafeText,
    SafeToken,
    count_sentences,
    find_urls,
)
from groww_capstone.models.domain import MAX_REPLY_SENTENCES
from groww_capstone.models.enums import FactTopic, PlanType, QuestionIntent, SourceCategory

Code = SafeToken


class RetryStrategy(StrEnum):
    INITIAL = "initial"
    SECTION_TARGETED = "section_targeted"  # initial retrieval found the wrong section
    PLAN_LABELLED = "plan_labelled"  # evidence lacked a plan label
    CONDITIONS = "conditions"  # exit-load evidence lacked its conditions
    WIDEN_SOURCES = "widen_sources"  # candidates did not cover the topic (still approved only)
    TOPIC_EXPANSION = "topic_expansion"  # no candidates matched the topic vocabulary


class EvidenceRequirement(StrEnum):
    VERIFIED_SOURCE = "verified_source"
    SCHEME_MATCH = "scheme_match"
    PLAN_LABEL = "plan_label"
    TOPIC_MATCH = "topic_match"
    NUMERIC_WITH_UNIT = "numeric_with_unit"
    CONDITIONS_PRESERVED = "conditions_preserved"
    SINGLE_SOURCE_CITATION = "single_source_citation"


class RetrievalPlan(CapstoneModel):
    intent: QuestionIntent
    topic: FactTopic
    scheme_id: SafeToken | None = None
    plan: PlanType | None = None
    required_source_categories: list[SourceCategory]
    candidate_source_ids: list[SafeToken]
    search_queries: Annotated[list[Annotated[SafeText, Field(min_length=2, max_length=300)]],
                              Field(min_length=1, max_length=4)]
    evidence_requirements: list[EvidenceRequirement]
    clarification_required: bool = False
    clarification_reason: Code | None = None
    strategy: RetryStrategy = RetryStrategy.INITIAL
    allow_scheme_definitions: bool = False  # general question may use scheme-page definitions
    planner: Literal["deterministic", "llm_assisted"] = "deterministic"

    @field_validator("search_queries")
    @classmethod
    def _no_urls(cls, value: list[str]) -> list[str]:
        if any(find_urls(q) for q in value):
            raise ValueError("search queries may not contain URLs")
        return value


class TraceStage(StrEnum):
    INTAKE = "intake"
    SCOPE = "scope"
    PLAN = "plan"
    CANONICAL_LOOKUP = "canonical_lookup"
    SOURCE_SELECTION = "source_selection"
    RETRIEVE = "retrieve"
    GRADE = "grade"
    DECIDE = "decide"
    REFINE = "refine"
    DRAFT = "draft"
    VALIDATE = "validate"
    FINALIZE = "finalize"


class TraceEvent(CapstoneModel):
    """Safe structured trace: stage, codes, IDs, and scores. No question text, prompts, model
    output, or reasoning."""

    stage: TraceStage
    decision: Code
    intent: QuestionIntent | None = None
    retry_count: Annotated[int, Field(ge=0, le=10)] = 0
    source_ids: list[SafeToken] = Field(default_factory=list)
    chunk_ids: list[Annotated[str, Field(pattern=r"^chk_[a-z]{8,64}$")]] = Field(default_factory=list)
    scores: list[Annotated[float, Field(ge=-1.0, le=100.0)]] = Field(default_factory=list)
    codes: list[Code] = Field(default_factory=list)


class EvidenceRef(CapstoneModel):
    """A citation: one registered source revision (and the chunk the claim came from)."""

    source_id: SafeToken
    source_revision: Annotated[int, Field(ge=1)]
    official_url: Annotated[str, Field(min_length=10, max_length=2048)]
    title: Annotated[SafeText, Field(min_length=3, max_length=300)]
    chunk_id: Annotated[str, Field(pattern=r"^chk_[a-z]{8,64}$")] | None = None


class ClaimEvidence(CapstoneModel):
    """Internal claim-level evidence: which chunk span supports sentence ``sentence_index``."""

    sentence_index: Annotated[int, Field(ge=0, le=MAX_REPLY_SENTENCES - 1)]
    chunk_id: Annotated[str, Field(pattern=r"^chk_[a-z]{8,64}$")]
    source_id: SafeToken
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(ge=0)]


class FactualDraftCandidate(CapstoneModel):
    kind: Literal["factual"] = "factual"
    body: Annotated[SafeText, Field(min_length=10, max_length=900)]
    citation: EvidenceRef
    sources_last_checked: date  # date the cited page was last fetched and verified (IST)
    effective_date: date | None = None  # only when the cited text states one
    footer: Annotated[SafeText, Field(min_length=10, max_length=120)]
    claims: Annotated[list[ClaimEvidence], Field(min_length=1, max_length=MAX_REPLY_SENTENCES)]
    topic: FactTopic
    scheme_id: SafeToken | None = None
    plan: PlanType | None = None
    #: Internal note for the support team; never customer-facing.
    routing_note: Annotated[SafeText, Field(max_length=300)]

    @model_validator(mode="after")
    def _rules(self) -> FactualDraftCandidate:
        if count_sentences(self.body) > MAX_REPLY_SENTENCES:
            raise ValueError("a factual draft is limited to three sentences")
        if find_urls(self.body) or find_urls(self.footer):
            raise ValueError("links belong in the citation, not the body or footer")
        if any(c.source_id != self.citation.source_id for c in self.claims):
            raise ValueError("every claim must come from the single cited source")
        if self.sources_last_checked.isoformat() not in self.footer:
            raise ValueError("the footer must show the source's last-checked date")
        return self

    @property
    def customer_text(self) -> str:
        return f"{self.body}\n\nSource: {self.citation.official_url}\n{self.footer}"


class RefusalResult(CapstoneModel):
    kind: Literal["refusal"] = "refusal"
    category: Code
    intent: QuestionIntent
    message: Annotated[SafeText, Field(min_length=10, max_length=600)]
    educational_link: EvidenceRef | None = None
    routing_note: Annotated[SafeText, Field(max_length=300)]

    @model_validator(mode="after")
    def _links(self) -> RefusalResult:
        if find_urls(self.message):
            raise ValueError("the refusal message itself carries no links")
        return self


class ClarificationResult(CapstoneModel):
    kind: Literal["clarification"] = "clarification"
    reason_code: Code
    message: Annotated[SafeText, Field(min_length=10, max_length=600)]
    options: list[Annotated[SafeText, Field(max_length=120)]] = Field(default_factory=list)
    routing_note: Annotated[SafeText, Field(max_length=300)]


class InsufficientEvidenceResult(CapstoneModel):
    kind: Literal["insufficient_evidence"] = "insufficient_evidence"
    reason_code: Code
    message: Annotated[SafeText, Field(min_length=10, max_length=900)]
    documents_attempted: list[Annotated[SafeText, Field(min_length=3, max_length=300)]]
    retrieval_attempts: Annotated[int, Field(ge=0, le=4)]
    educational_link: EvidenceRef | None = None
    routing_note: Annotated[SafeText, Field(max_length=300)]

    @model_validator(mode="after")
    def _no_facts(self) -> InsufficientEvidenceResult:
        if find_urls(self.message):
            raise ValueError("the fallback message carries no links")
        return self


class CanonicalMatchResult(CapstoneModel):
    kind: Literal["canonical_match"] = "canonical_match"
    explainer_id: Annotated[str, Field(pattern=r"^[a-z]{2,8}_[a-z]{8,64}$")]
    explainer_revision: Annotated[int, Field(ge=1)]
    topic_key: SafeToken
    routing_note: Annotated[SafeText, Field(max_length=300)]


RagResult = Annotated[
    FactualDraftCandidate | RefusalResult | ClarificationResult | InsufficientEvidenceResult
    | CanonicalMatchResult,
    Field(discriminator="kind"),
]
RAG_RESULT_ADAPTER: TypeAdapter[RagResult] = TypeAdapter(
    RagResult, config=ConfigDict(hide_input_in_errors=True)
)


class RagRun(CapstoneModel):
    result: RagResult
    trace: list[TraceEvent]
    retrieval_attempts: Annotated[int, Field(ge=0, le=4)]
    final_plan: RetrievalPlan | None = None
    #: Phase 4: the graded evidence set and the sources searched, for the independent reviewer.
    evidence_chunk_ids: list[Annotated[str, Field(pattern=r"^chk_[a-z]{8,64}$")]] = Field(
        default_factory=list)
    searched_source_ids: list[SafeToken] = Field(default_factory=list)
    #: Phase 6: canonical reuse decision (codes and IDs only), None if no lookup was made.
    canonical: dict[str, str | int | None] | None = None
