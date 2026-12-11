"""Lifecycle states and action types. Values match the CHECK constraints in migrations/0001."""

from __future__ import annotations

from enum import StrEnum


class DatasetKind(StrEnum):
    HISTORICAL = "historical"
    LIVE = "live"


class SourceCategory(StrEnum):
    SCHEME_INFORMATION_DOCUMENT = "scheme_information_document"
    KEY_INFORMATION_MEMORANDUM = "key_information_memorandum"
    FACTSHEET = "factsheet"
    SCHEME_PAGE = "scheme_page"
    REGULATOR_GUIDANCE = "regulator_guidance"
    INVESTOR_EDUCATION = "investor_education"
    PLATFORM_HELP = "platform_help"


class VerificationStatus(StrEnum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    STALE = "stale"
    FAILED = "failed"


class ImportRejectionReason(StrEnum):
    MISSING_FIELD = "missing_field"
    INVALID_REVIEW_ID = "invalid_review_id"
    INVALID_RATING = "invalid_rating"
    INVALID_DATE = "invalid_date"
    FUTURE_DATE = "future_date"
    EMPTY_CONTENT = "empty_content"
    CONTENT_TOO_LONG = "content_too_long"
    UNSAFE_CONTENT = "unsafe_content"


class RunStatus(StrEnum):
    """Weekly run lifecycle. Phase 5 uses pending -> running -> awaiting_approval |
    insufficient_data | blocked | failed. ``created``/``completed`` are legacy (Phase 2) values."""

    PENDING = "pending"
    RUNNING = "running"
    CREATED = "created"
    INSUFFICIENT_DATA = "insufficient_data"
    BLOCKED = "blocked"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"


class PulseStatus(StrEnum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    CONTENT_APPROVED = "content_approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class IncompleteReason(StrEnum):
    INSUFFICIENT_REVIEWS = "insufficient_reviews"
    INSUFFICIENT_QUOTES = "insufficient_quotes"
    NO_THEMES = "no_themes"
    VALIDATION_FAILED = "validation_failed"
    # Phase 5
    INSUFFICIENT_THEMES = "insufficient_themes"
    INSUFFICIENT_ACTIONS = "insufficient_actions"
    STALE_DATA = "stale_data"
    NO_DATA = "no_data"


class QuestionOrigin(StrEnum):
    SYNTHETIC_FIXTURE = "synthetic_fixture"
    USER_SUBMITTED = "user_submitted"
    IMPORTED = "imported"


class QuestionStatus(StrEnum):
    """Queue lifecycle of one question occurrence (Phase 4; values match migrations/0003).

    pending -> processing -> awaiting_human_review -> approved | rejected (Phase 7 decides).
    processing -> pending (retryable failure / abandoned lease) or failed (attempts exhausted; an
    explicit fallback draft is still created for human review)."""

    PENDING = "pending"
    PROCESSING = "processing"
    AWAITING_HUMAN_REVIEW = "awaiting_human_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    FAILED = "failed"


class QuestionIntent(StrEnum):
    FACTUAL = "factual"
    ADVICE = "advice"
    RECOMMENDATION = "recommendation"
    COMPARISON = "comparison"
    RETURNS = "returns"
    ACCOUNT_SPECIFIC = "account_specific"
    OUT_OF_SCOPE = "out_of_scope"
    UNKNOWN = "unknown"


class ReplyKind(StrEnum):
    """Kind of reply draft; also the question's terminal outcome."""

    FACTUAL = "factual"
    REFUSAL = "refusal"
    CLARIFICATION = "clarification"  # Phase 4
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"  # explicit fallback


class DraftStatus(StrEnum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    CONTENT_APPROVED = "content_approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class Author(StrEnum):
    AGENT = "agent"
    HUMAN = "human"


class ReviewerCheck(StrEnum):
    GROUNDING = "grounding"
    NUMBERS_SUPPORTED = "numbers_supported"
    CITATION_COUNT = "citation_count"
    URL_ALLOWLIST = "url_allowlist"
    SENTENCE_LIMIT = "sentence_limit"
    ADVICE = "advice"
    COMPARISON = "comparison"
    RETURNS = "returns"
    PRIVACY = "privacy"
    # ---- Phase 4: independent compliance reviewer
    RESPONSIVENESS = "responsiveness"
    TOPIC_MATCH = "topic_match"
    SCHEME_MATCH = "scheme_match"
    PLAN_MATCH = "plan_match"
    CLAIM_RELATIONSHIP = "claim_relationship"
    CONDITIONS = "conditions"
    FRESHNESS = "freshness"
    FOOTER = "footer"
    RECOMMENDATION = "recommendation"
    INTERNAL_NOTE = "internal_note"
    ROUTE_CONSISTENCY = "route_consistency"
    MESSAGE_INTEGRITY = "message_integrity"
    LLM_SECOND_OPINION = "llm_second_opinion"


class ReviewerVerdict(StrEnum):
    PASS = "pass"
    REVISE = "revise"
    REFUSE = "refuse"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    CLARIFICATION_REQUIRED = "clarification_required"


class CheckStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    NOT_APPLICABLE = "not_applicable"


class FindingSeverity(StrEnum):
    BLOCKING = "blocking"
    WARNING = "warning"


class ExplainerStatus(StrEnum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    STALE = "stale"
    SUPERSEDED = "superseded"


class TargetType(StrEnum):
    WEEKLY_PULSE = "weekly_pulse"
    REPLY_DRAFT = "reply_draft"
    CANONICAL_EXPLAINER = "canonical_explainer"


class ApprovalKind(StrEnum):
    CONTENT_APPROVAL = "content_approval"
    ACTION_AUTHORIZATION = "action_authorization"


class ActionType(StrEnum):
    CONTENT_REVIEW = "content_review"  # content approval only; never an external call
    GOOGLE_DOCS_APPEND = "google_docs_append"
    GMAIL_CREATE_DRAFT = "gmail_create_draft"
    # There is deliberately no "send email" action type.


EXTERNAL_ACTIONS = frozenset({ActionType.GOOGLE_DOCS_APPEND, ActionType.GMAIL_CREATE_DRAFT})


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    INVALIDATED = "invalidated"
    CONSUMED = "consumed"


class ExecutionMode(StrEnum):
    DRY_RUN = "dry_run"
    LIVE = "live"


class ExecutionStatus(StrEnum):
    RESERVED = "reserved"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"
    DRY_RUN_RECORDED = "dry_run_recorded"


# ------------------------------------------------------------------ Phase 3: official corpus
class CorpusOrigin(StrEnum):
    """Where a registered source came from. Values match migrations/0002."""

    ASSIGNMENT_PROVIDED = "assignment_provided"
    RECONSTRUCTED_REPLACEMENT = "reconstructed_replacement"
    ADDITIONAL_EDUCATIONAL = "additional_educational"


class PlanType(StrEnum):
    DIRECT = "direct"
    REGULAR = "regular"
    NOT_APPLICABLE = "not_applicable"


class FetchStatus(StrEnum):
    NOT_FETCHED = "not_fetched"
    FETCHED = "fetched"
    ACCESS_DENIED = "access_denied"
    HTTP_ERROR = "http_error"
    NETWORK_ERROR = "network_error"
    ROBOTS_DISALLOWED = "robots_disallowed"
    INVALID_CONTENT_TYPE = "invalid_content_type"
    TOO_LARGE = "too_large"
    REDIRECT_REJECTED = "redirect_rejected"
    SSRF_BLOCKED = "ssrf_blocked"


class ExtractionStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"  # usable content, but some sections were excluded (see flags)
    EMPTY = "empty"
    DYNAMIC_PLACEHOLDER = "dynamic_placeholder"  # client-side rendered / placeholder values only
    LAYOUT_CHANGED = "layout_changed"  # configured content anchors not found


class FactTopic(StrEnum):
    SCHEME_IDENTITY = "scheme_identity"
    PLAN_IDENTITY = "plan_identity"
    SCHEME_CATEGORY = "scheme_category"
    EXPENSE_RATIO = "expense_ratio"
    EXIT_LOAD = "exit_load"
    LOCK_IN = "lock_in"
    MINIMUM_INVESTMENT = "minimum_investment"
    KYC = "kyc"
    REDEMPTION = "redemption"
    NAV = "nav"
    FEE_DEFINITION = "fee_definition"
    SCHEME_RESTRICTION = "scheme_restriction"
    GENERAL = "general"
