"""Typed domain models for the foundation.

Structural constraints are enforced here; semantic checks (grounding, allowlist membership,
verbatim quotes) are enforced by deterministic validators in later phases. Incomplete, blocked, and
insufficient-evidence results are separate types so nothing has to invent quotes or citations to
satisfy a schema.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    field_validator,
    model_validator,
)

from groww_capstone.models.common import (
    CapstoneModel,
    Identifier,
    SafeText,
    SafeToken,
    Sha256Hex,
    UtcDatetime,
    count_sentences,
    count_words,
    find_urls,
)
from groww_capstone.models.enums import (
    EXTERNAL_ACTIONS,
    ActionType,
    ApprovalKind,
    ApprovalStatus,
    Author,
    CorpusOrigin,
    DatasetKind,
    DraftStatus,
    ExecutionMode,
    ExecutionStatus,
    ExplainerStatus,
    FetchStatus,
    FindingSeverity,
    ImportRejectionReason,
    IncompleteReason,
    PlanType,
    PulseStatus,
    QuestionIntent,
    QuestionOrigin,
    QuestionStatus,
    ReplyKind,
    ReviewerCheck,
    RunStatus,
    SourceCategory,
    TargetType,
    VerificationStatus,
)

MAX_THEMES = 5
TOP_THEMES = 3
PULSE_QUOTES = 3
PULSE_ACTION_IDEAS = 3
MAX_PULSE_WORDS = 250
MAX_REPLY_SENTENCES = 3
MAX_EXPLAINER_BULLETS = 6
EXPLAINER_SOURCE_LINKS = 2
REPEATED_QUESTION_THRESHOLD = 5

IsoWeek = Annotated[str, StringConstraints(pattern=r"^\d{4}-W(0[1-9]|[1-4]\d|5[0-3])$")]
ExternalReviewId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}$")]
HISTORICAL_LABEL_PREFIX = "Historical dataset"


def _check_https_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("official URLs must be absolute https URLs")
    if parts.username or parts.password or parts.port not in (None, 443):
        raise ValueError("official URLs must not contain credentials or custom ports")
    if parts.fragment:
        raise ValueError("official URLs must not contain fragments")
    return url


HttpsUrl = Annotated[str, StringConstraints(min_length=10, max_length=2048)]


# ================================================================== sources
class SourceRecord(CapstoneModel):
    source_id: SafeToken
    title: Annotated[SafeText, Field(min_length=3, max_length=300)]
    publisher: Annotated[SafeText, Field(min_length=2, max_length=200)]
    official_url: HttpsUrl
    category: SourceCategory
    scheme_name: Annotated[SafeText, Field(max_length=200)] | None = None
    revision: Annotated[int, Field(ge=0)] = 0
    last_checked_at: UtcDatetime | None = None
    snapshot_sha256: Sha256Hex | None = None
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    # ---- Phase 3 provenance (defaults keep Phase 2 records valid)
    corpus_origin: CorpusOrigin | None = None
    scheme_id: SafeToken | None = None
    plan_type: PlanType = PlanType.NOT_APPLICABLE
    fetch_status: FetchStatus = FetchStatus.NOT_FETCHED
    #: Date a financial value became effective, only when the source states it explicitly.
    #: Never the fetch date.
    effective_date: date | None = None

    @field_validator("official_url")
    @classmethod
    def _https_only(cls, value: str) -> str:
        return _check_https_url(value)

    @model_validator(mode="after")
    def _verification_needs_evidence(self) -> SourceRecord:
        if self.verification_status is VerificationStatus.VERIFIED:
            if self.last_checked_at is None or self.snapshot_sha256 is None or self.revision < 1:
                raise ValueError("a verified source needs last_checked_at, snapshot hash, revision")
            if self.fetch_status is not FetchStatus.FETCHED and self.revision < 1:
                raise ValueError("a verified source needs a successful fetch")
        if self.scheme_id is not None and self.scheme_name is None:
            raise ValueError("a scheme_id requires a scheme_name")
        if self.scheme_id is None and self.plan_type is not PlanType.NOT_APPLICABLE:
            raise ValueError("a plan type requires a scheme")
        return self


class EvidenceReference(CapstoneModel):
    source_id: SafeToken
    source_revision: Annotated[int, Field(ge=1)]
    official_url: HttpsUrl
    title: Annotated[SafeText, Field(min_length=3, max_length=300)]
    chunk_id: SafeToken | None = None

    @field_validator("official_url")
    @classmethod
    def _https_only(cls, value: str) -> str:
        return _check_https_url(value)


# ================================================================== reviews
class ReviewRecord(CapstoneModel):
    """A privacy-sanitized review. There is no raw counterpart anywhere."""

    review_id: Identifier
    import_id: Identifier
    external_review_id: ExternalReviewId
    dataset_kind: DatasetKind
    text: Annotated[SafeText, Field(min_length=1, max_length=5000)]
    text_sha256: Sha256Hex
    rating: Annotated[int, Field(ge=1, le=5)]
    review_date: date  # IST calendar date
    iso_week: IsoWeek
    was_redacted: bool
    redaction_counts: dict[str, Annotated[int, Field(ge=1)]] = Field(default_factory=dict)
    quote_eligible: bool
    word_count: Annotated[int, Field(ge=1)]

    @model_validator(mode="after")
    def _quote_rules(self) -> ReviewRecord:
        if self.was_redacted and self.quote_eligible:
            raise ValueError("a redacted review cannot be quote-eligible")
        if self.was_redacted != bool(self.redaction_counts):
            raise ValueError("was_redacted must match redaction_counts")
        return self


class ReviewImportResult(CapstoneModel):
    """Aggregate, privacy-safe import summary: counts and reason codes only."""

    import_id: Identifier
    dataset_kind: DatasetKind
    source_label: SafeToken
    rows_read: Annotated[int, Field(ge=0)]
    rows_imported: Annotated[int, Field(ge=0)]
    rows_duplicate_id: Annotated[int, Field(ge=0)] = 0
    rows_duplicate_content: Annotated[int, Field(ge=0)] = 0
    rows_already_stored: Annotated[int, Field(ge=0)] = 0
    rows_rejected: Annotated[int, Field(ge=0)] = 0
    rows_redacted: Annotated[int, Field(ge=0)] = 0
    rows_quote_eligible: Annotated[int, Field(ge=0)] = 0
    rejection_reasons: dict[ImportRejectionReason, int] = Field(default_factory=dict)
    redaction_categories: dict[str, int] = Field(default_factory=dict)
    min_review_date: date | None = None
    max_review_date: date | None = None
    reviews_per_iso_week: dict[str, int] = Field(default_factory=dict)
    rating_distribution: dict[int, int] = Field(default_factory=dict)
    data_is_stale: bool = False
    period_label: SafeText

    @model_validator(mode="after")
    def _counts_add_up(self) -> ReviewImportResult:
        accounted = (
            self.rows_imported
            + self.rows_duplicate_id
            + self.rows_duplicate_content
            + self.rows_already_stored
            + self.rows_rejected
        )
        if accounted != self.rows_read:
            raise ValueError("import counts do not add up to rows_read")
        if sum(self.rejection_reasons.values()) != self.rows_rejected:
            raise ValueError("rejection reasons do not add up to rows_rejected")
        if self.dataset_kind is DatasetKind.HISTORICAL and not self.period_label.startswith(
            HISTORICAL_LABEL_PREFIX
        ):
            raise ValueError("historical imports must be labelled as historical")
        return self


# ================================================================== weekly loop
class WeeklyRun(CapstoneModel):
    run_id: Identifier
    mode: DatasetKind
    iso_week: IsoWeek
    window_start: date
    window_end: date
    as_of_date: date
    status: RunStatus
    review_count: Annotated[int, Field(ge=0)]
    period_label: SafeText
    insufficient_reason: IncompleteReason | None = None
    created_at: UtcDatetime

    @model_validator(mode="after")
    def _consistency(self) -> WeeklyRun:
        if self.window_end < self.window_start:
            raise ValueError("window_end before window_start")
        if (self.status is RunStatus.INSUFFICIENT_DATA) != (self.insufficient_reason is not None):
            raise ValueError("insufficient_reason must be set exactly when data is insufficient")
        if self.mode is DatasetKind.HISTORICAL and not self.period_label.startswith(
            HISTORICAL_LABEL_PREFIX
        ):
            raise ValueError("historical runs must be labelled as historical")
        return self


class Theme(CapstoneModel):
    theme_id: Identifier
    rank: Annotated[int, Field(ge=1, le=MAX_THEMES)]
    label: Annotated[SafeText, Field(min_length=2, max_length=80)]
    description: Annotated[SafeText, Field(max_length=300)] = ""
    review_ids: Annotated[list[Identifier], Field(min_length=1)]
    is_confusion: bool = False

    @property
    def review_count(self) -> int:
        return len(self.review_ids)

    @field_validator("review_ids")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("duplicate review IDs in theme")
        return value


class ReviewQuote(CapstoneModel):
    review_id: Identifier
    theme_id: Identifier | None = None
    text: Annotated[SafeText, Field(min_length=3, max_length=300)]


class ProductActionIdea(CapstoneModel):
    theme_id: Identifier
    text: Annotated[SafeText, Field(min_length=5, max_length=300)]


class RepeatedQuestionRef(CapstoneModel):
    group_id: Identifier
    canonical_question: Annotated[SafeText, Field(min_length=3, max_length=300)]
    member_count: Annotated[int, Field(ge=REPEATED_QUESTION_THRESHOLD)]


def _validate_themes(themes: list[Theme]) -> None:
    if len(themes) > MAX_THEMES:
        raise ValueError(f"at most {MAX_THEMES} themes")
    ranks = [t.rank for t in themes]
    if sorted(ranks) != list(range(1, len(themes) + 1)):
        raise ValueError("theme ranks must be 1..n without gaps")


class WeeklyPulse(CapstoneModel):
    """A completed pulse. Every structural rule must hold; otherwise use IncompleteWeeklyPulse."""

    kind: Literal["completed"] = "completed"
    pulse_id: Identifier
    run_id: Identifier
    revision: Annotated[int, Field(ge=1)]
    status: PulseStatus = PulseStatus.DRAFT
    dataset_kind: DatasetKind
    iso_week: IsoWeek
    period_label: SafeText
    themes: Annotated[list[Theme], Field(min_length=1)]
    quotes: list[ReviewQuote]
    action_ideas: list[ProductActionIdea]
    repeated_questions: list[RepeatedQuestionRef] = Field(default_factory=list)
    body_markdown: Annotated[SafeText, Field(min_length=1)]
    created_at: UtcDatetime

    @property
    def top_themes(self) -> list[Theme]:
        return sorted(self.themes, key=lambda t: t.rank)[:TOP_THEMES]

    @property
    def word_count(self) -> int:
        return count_words(self.body_markdown)

    @model_validator(mode="after")
    def _structure(self) -> WeeklyPulse:
        _validate_themes(self.themes)
        if len(self.quotes) != PULSE_QUOTES:
            raise ValueError(f"a completed pulse needs exactly {PULSE_QUOTES} quotes")
        if len({q.review_id for q in self.quotes}) != PULSE_QUOTES:
            raise ValueError("quotes must come from distinct reviews")
        if len(self.action_ideas) != PULSE_ACTION_IDEAS:
            raise ValueError(f"a completed pulse needs exactly {PULSE_ACTION_IDEAS} action ideas")
        theme_ids = {t.theme_id for t in self.themes}
        if any(a.theme_id not in theme_ids for a in self.action_ideas):
            raise ValueError("every action idea must reference a pulse theme")
        if self.word_count > MAX_PULSE_WORDS:
            raise ValueError(f"pulse exceeds {MAX_PULSE_WORDS} words")
        if self.dataset_kind is DatasetKind.HISTORICAL:
            if not self.period_label.startswith(HISTORICAL_LABEL_PREFIX):
                raise ValueError("historical pulses must be labelled as historical")
            if HISTORICAL_LABEL_PREFIX.lower() not in self.body_markdown.lower():
                raise ValueError("historical pulse body must state that the data is historical")
        return self


class IncompleteWeeklyPulse(CapstoneModel):
    """Honest result when a valid pulse cannot be produced. Holds no invented content."""

    kind: Literal["incomplete"] = "incomplete"
    run_id: Identifier
    dataset_kind: DatasetKind
    iso_week: IsoWeek
    period_label: SafeText
    reason: IncompleteReason
    review_count: Annotated[int, Field(ge=0)]
    eligible_quote_count: Annotated[int, Field(ge=0)] = 0
    message: Annotated[SafeText, Field(min_length=5, max_length=500)]


# ================================================================== investor loop
class InvestorQuestion(CapstoneModel):
    """One privacy-sanitized question occurrence. There is no raw counterpart anywhere."""

    question_id: Identifier
    text: Annotated[SafeText, Field(min_length=3, max_length=2000)]
    origin: QuestionOrigin
    status: QuestionStatus = QuestionStatus.PENDING
    intent: QuestionIntent | None = None
    scheme_name: Annotated[SafeText, Field(max_length=200)] | None = None
    was_redacted: bool = False
    redaction_counts: dict[str, Annotated[int, Field(ge=1)]] = Field(default_factory=dict)
    received_at: UtcDatetime
    iso_week: IsoWeek
    frequency_group_id: Identifier | None = None
    # ---- Phase 4 queue and weekly-loop metadata (safe codes and IDs only)
    occurrence_id: Identifier | None = None
    terminal_outcome: ReplyKind | None = None
    scheme_id: SafeToken | None = None
    plan_type: PlanType | None = None
    topic: SafeToken | None = None
    factual_intent: SafeToken | None = None
    frequency_eligible: bool = False
    attempt_count: Annotated[int, Field(ge=0)] = 0
    last_error_code: SafeToken | None = None

    @model_validator(mode="before")
    @classmethod
    def _default_occurrence(cls, data: object) -> object:
        """The occurrence ID is derived from the (opaque) question ID unless given."""
        if isinstance(data, dict) and not data.get("occurrence_id"):
            qid = data.get("question_id")
            if isinstance(qid, str) and "_" in qid:
                data = {**data, "occurrence_id": "occ_" + qid.split("_", 1)[1]}
        return data

    @model_validator(mode="after")
    def _redaction_consistency(self) -> InvestorQuestion:
        if self.was_redacted != bool(self.redaction_counts):
            raise ValueError("was_redacted must match redaction_counts")
        if self.plan_type is PlanType.NOT_APPLICABLE:
            raise ValueError("a question plan is direct, regular, or unspecified")
        return self


class QuestionFrequencyGroup(CapstoneModel):
    group_id: Identifier
    iso_week: IsoWeek
    canonical_question: Annotated[SafeText, Field(min_length=3, max_length=300)]
    scheme_name: Annotated[SafeText, Field(max_length=200)] | None = None
    intent: QuestionIntent
    question_ids: Annotated[list[Identifier], Field(min_length=1)]

    @property
    def member_count(self) -> int:
        return len(self.question_ids)

    @property
    def meets_pulse_threshold(self) -> bool:
        return self.member_count >= REPEATED_QUESTION_THRESHOLD

    @field_validator("question_ids")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("duplicate question IDs in group")
        return value


class _ReplyBase(CapstoneModel):
    draft_id: Identifier
    question_id: Identifier
    revision: Annotated[int, Field(ge=1)]
    status: DraftStatus = DraftStatus.DRAFT
    author: Author = Author.AGENT
    body: Annotated[SafeText, Field(min_length=1, max_length=1200)]
    #: Internal note for the support team. Never sent externally.
    routing_note: Annotated[SafeText, Field(max_length=500)] = ""
    created_at: UtcDatetime

    @field_validator("body")
    @classmethod
    def _sentence_limit(cls, value: str) -> str:
        if count_sentences(value) > MAX_REPLY_SENTENCES:
            raise ValueError(f"replies are limited to {MAX_REPLY_SENTENCES} sentences")
        return value


class FactualReplyDraft(_ReplyBase):
    kind: Literal[ReplyKind.FACTUAL] = ReplyKind.FACTUAL
    citation: EvidenceReference  # exactly one, by construction
    sources_last_updated: date  # rendered as the "Last updated from sources" footer

    @model_validator(mode="after")
    def _single_citation(self) -> FactualReplyDraft:
        urls = find_urls(self.body)
        if len(urls) > 1 or any(u != self.citation.official_url for u in urls):
            raise ValueError("a factual reply cites exactly one official source")
        return self


class RefusalReplyDraft(_ReplyBase):
    kind: Literal[ReplyKind.REFUSAL] = ReplyKind.REFUSAL
    refused_intent: QuestionIntent
    educational_link: EvidenceReference | None = None

    @model_validator(mode="after")
    def _refusal_rules(self) -> RefusalReplyDraft:
        if self.refused_intent is QuestionIntent.FACTUAL:
            raise ValueError("a refusal cannot be for a factual intent")
        allowed = {self.educational_link.official_url} if self.educational_link else set()
        if any(u not in allowed for u in find_urls(self.body)):
            raise ValueError("a refusal may only link its official educational source")
        return self


class ClarificationReplyDraft(_ReplyBase):
    """Asks the investor to narrow the question (scheme or plan). Asserts no facts, no links."""

    kind: Literal[ReplyKind.CLARIFICATION] = ReplyKind.CLARIFICATION
    reason_code: SafeToken
    options: list[Annotated[SafeText, Field(min_length=2, max_length=120)]] = Field(
        default_factory=list)

    @model_validator(mode="after")
    def _no_links(self) -> ClarificationReplyDraft:
        if find_urls(self.body):
            raise ValueError("a clarification does not cite sources")
        return self


class InsufficientEvidenceReply(_ReplyBase):
    """Polite fallback: asserts no facts, names the documents searched."""

    kind: Literal[ReplyKind.INSUFFICIENT_EVIDENCE] = ReplyKind.INSUFFICIENT_EVIDENCE
    documents_searched: list[Annotated[SafeText, Field(min_length=3, max_length=300)]]
    retrieval_attempts: Annotated[int, Field(ge=0, le=4)]

    @model_validator(mode="after")
    def _no_links(self) -> InsufficientEvidenceReply:
        if find_urls(self.body):
            raise ValueError("an insufficient-evidence reply does not cite sources")
        return self


ReplyDraft = Annotated[
    FactualReplyDraft | RefusalReplyDraft | ClarificationReplyDraft | InsufficientEvidenceReply,
    Field(discriminator="kind"),
]
#: Use this adapter (not a bare ``TypeAdapter(ReplyDraft)``): it hides inputs in errors.
REPLY_DRAFT_ADAPTER: TypeAdapter[ReplyDraft] = TypeAdapter(
    ReplyDraft, config=ConfigDict(hide_input_in_errors=True)
)


class PrivacyRejectionResult(CapstoneModel):
    """Outcome when a question could not be safely accepted. Not a reply draft."""

    kind: Literal["privacy_rejection"] = "privacy_rejection"
    error_code: SafeToken
    categories: dict[str, Annotated[int, Field(ge=1)]]
    public_message: Annotated[SafeText, Field(min_length=5, max_length=300)]
    created_at: UtcDatetime


class ReviewerFinding(CapstoneModel):
    finding_id: Identifier
    draft_id: Identifier
    revision: Annotated[int, Field(ge=1)]
    check: ReviewerCheck
    passed: bool
    severity: FindingSeverity
    detail_code: SafeToken
    created_at: UtcDatetime
    review_round: Annotated[int, Field(ge=1, le=3)] = 1


class CanonicalExplainer(CapstoneModel):
    """A completed explainer: ≤ 6 bullets and exactly 2 official source links."""

    kind: Literal["completed"] = "completed"
    explainer_id: Identifier
    topic_key: SafeToken
    scheme_name: Annotated[SafeText, Field(max_length=200)] | None = None
    revision: Annotated[int, Field(ge=1)]
    status: ExplainerStatus = ExplainerStatus.DRAFT
    bullets: Annotated[
        list[Annotated[SafeText, Field(min_length=3, max_length=300)]],
        Field(min_length=1, max_length=MAX_EXPLAINER_BULLETS),
    ]
    sources: list[EvidenceReference]
    created_at: UtcDatetime
    approved_at: UtcDatetime | None = None
    # ---- Phase 5 provenance (optional so Phase 2 constructions stay valid)
    title: Annotated[SafeText, Field(min_length=3, max_length=120)] | None = None
    summary: Annotated[SafeText, Field(max_length=300)] | None = None
    factual_topic: SafeToken | None = None
    scheme_id: SafeToken | None = None
    plan_type: PlanType | None = None
    run_id: Identifier | None = None
    confusion_id: Identifier | None = None
    related_review_ids: list[Identifier] = Field(default_factory=list)
    sources_last_checked: dict[str, date] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _sources(self) -> CanonicalExplainer:
        if len(self.sources) != EXPLAINER_SOURCE_LINKS:
            raise ValueError(f"an explainer needs exactly {EXPLAINER_SOURCE_LINKS} official links")
        if len({s.official_url for s in self.sources}) != EXPLAINER_SOURCE_LINKS:
            raise ValueError("explainer source links must be distinct")
        allowed = {s.official_url for s in self.sources}
        if any(u not in allowed for b in self.bullets for u in find_urls(b)):
            raise ValueError("explainer bullets may only link its official sources")
        if (self.status is ExplainerStatus.APPROVED) != (self.approved_at is not None):
            raise ValueError("approved_at must be set exactly when approved")
        return self


class BlockedExplainer(CapstoneModel):
    """Honest result when a valid explainer cannot be produced. Holds no invented facts."""

    kind: Literal["blocked"] = "blocked"
    topic_key: SafeToken
    reason: Literal["missing_official_sources", "sources_not_verified", "validation_failed",
                    "no_recurring_confusion", "insufficient_relevant_sources", "source_stale",
                    "no_index"]
    available_source_count: Annotated[int, Field(ge=0, le=EXPLAINER_SOURCE_LINKS - 1)] = 0
    # ---- Phase 5 (optional; safe codes and IDs only)
    reason_codes: list[SafeToken] = Field(default_factory=list)
    confusion_id: Identifier | None = None
    run_id: Identifier | None = None


# ================================================================== approvals
class ApprovalAction(CapstoneModel):
    """What is being approved: the binding. Content approval and action authorization differ."""

    kind: ApprovalKind
    action_type: ActionType
    target_type: TargetType
    target_id: Identifier
    content_revision: Annotated[int, Field(ge=1)]
    content_sha256: Sha256Hex
    destination_fingerprint: Sha256Hex | None = None
    destination_label: SafeToken | None = None

    @model_validator(mode="after")
    def _kind_rules(self) -> ApprovalAction:
        if self.kind is ApprovalKind.CONTENT_APPROVAL:
            if self.action_type is not ActionType.CONTENT_REVIEW:
                raise ValueError("content approval uses action_type content_review")
            if self.destination_fingerprint is not None:
                raise ValueError("content approval has no destination")
        else:
            if self.action_type not in EXTERNAL_ACTIONS:
                raise ValueError("action authorization requires an external action type")
            if self.destination_fingerprint is None or self.destination_label is None:
                raise ValueError("action authorization requires an exact destination")
            if self.target_type is TargetType.REPLY_DRAFT:
                raise ValueError("reply drafts are not delivered through external actions")
        return self


class ApprovalRecord(CapstoneModel):
    approval_id: Identifier
    action: ApprovalAction
    status: ApprovalStatus = ApprovalStatus.PENDING
    content_approval_id: Identifier | None = None
    approver_id: SafeToken | None = None
    decided_at: UtcDatetime | None = None
    created_at: UtcDatetime
    invalidated_at: UtcDatetime | None = None
    invalidation_reason: SafeToken | None = None

    @model_validator(mode="after")
    def _decision_rules(self) -> ApprovalRecord:
        decided = self.status in (
            ApprovalStatus.APPROVED,
            ApprovalStatus.REJECTED,
            ApprovalStatus.CONSUMED,
        )
        if decided and (self.approver_id is None or self.decided_at is None):
            raise ValueError("a decided approval needs approver_id and decided_at")
        if self.status is ApprovalStatus.PENDING and self.decided_at is not None:
            raise ValueError("a pending approval cannot have a decision time")
        is_action = self.action.kind is ApprovalKind.ACTION_AUTHORIZATION
        if is_action != (self.content_approval_id is not None):
            raise ValueError("action authorizations (only) must reference a content approval")
        if (self.status is ApprovalStatus.INVALIDATED) != (self.invalidated_at is not None):
            raise ValueError("invalidated_at must be set exactly when invalidated")
        return self


class ExecutionRecord(CapstoneModel):
    execution_id: Annotated[str, StringConstraints(pattern=r"^exe_[a-z]{20,64}$")]
    approval_id: Identifier
    action_type: ActionType
    mode: ExecutionMode
    status: ExecutionStatus
    external_ref: SafeToken | None = None
    error_code: SafeToken | None = None
    created_at: UtcDatetime
    completed_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _rules(self) -> ExecutionRecord:
        if self.action_type not in EXTERNAL_ACTIONS:
            raise ValueError("only external actions are executed")
        if self.mode is ExecutionMode.DRY_RUN and self.status not in (
            ExecutionStatus.RESERVED,
            ExecutionStatus.DRY_RUN_RECORDED,
        ):
            raise ValueError("dry-run executions never reach an external outcome")
        if self.mode is ExecutionMode.LIVE and self.status is ExecutionStatus.DRY_RUN_RECORDED:
            raise ValueError("live executions cannot be recorded as dry runs")
        return self
