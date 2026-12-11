"""Privacy guards for every trust boundary (docs/security.md §4).

Untrusted input is a plain ``str``. The only way to obtain :class:`SanitizedText` is through one of
the sanitizing guards below, so code that requires ``SanitizedText`` cannot receive raw input by
accident.

Policies:

* ``guard_investor_question`` / ``guard_review_text`` — **redact**, then re-scan; reject when the
  content is ambiguous, cannot be sanitized cleanly, or is nothing but placeholders.
* ``guard_agent_state`` / ``guard_llm_request`` / ``guard_mcp_payload`` / ``guard_human_edit`` —
  **reject** on any finding. Data reaching these boundaries must already be sanitized; a finding
  means something bypassed an earlier boundary, or a human/LLM introduced it.
* ``guard_log_value`` — used by the logger; returns whether a single value may be written.

No guard ever returns, raises, or logs the sensitive value. Errors carry category counts only.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeVar

from groww_capstone.errors import AmbiguousContentError, PrivacyViolationError
from groww_capstone.logging import is_loggable_value, log_event
from groww_capstone.privacy.detector import (
    PLACEHOLDER_RE,
    DetectionReport,
    PrivacyService,
    default_service,
)

_log = logging.getLogger(__name__)
_GUARD_TOKEN = object()

T = TypeVar("T")


class Boundary(StrEnum):
    INVESTOR_QUESTION = "investor_question"
    REVIEW = "review"
    AGENT_STATE = "agent_state"
    LLM_REQUEST = "llm_request"
    LOGGING = "logging"
    MCP_PAYLOAD = "mcp_payload"
    HUMAN_EDIT = "human_edit"


@dataclass(frozen=True, slots=True)
class SanitizedText:
    """Text that passed a sanitizing guard. Construct only via the guard functions."""

    value: str
    report: DetectionReport
    boundary: Boundary
    _token: object = field(repr=False, compare=False, default=None)

    def __post_init__(self) -> None:
        if self._token is not _GUARD_TOKEN:
            raise TypeError("SanitizedText can only be created by a privacy guard")

    @property
    def was_redacted(self) -> bool:
        return self.report.has_findings

    def __str__(self) -> str:
        return self.value

    def __repr__(self) -> str:
        return f"SanitizedText(chars={len(self.value)}, boundary={self.boundary}, report={self.report!r})"


def _emit(boundary: Boundary, outcome: str, report: DetectionReport) -> None:
    log_event(
        _log,
        "privacy.guard",
        level=logging.DEBUG if outcome == "clean" else logging.INFO,
        boundary=str(boundary),
        outcome=outcome,
        finding_count=report.total,
        categories=",".join(c.value for c in report.categories) or "none",
    )


def _reject(boundary: Boundary, report: DetectionReport, *, ambiguous: bool = False) -> None:
    _emit(boundary, "rejected", report)
    details = {"boundary": str(boundary), "categories": report.as_safe_dict()}
    if ambiguous:
        raise AmbiguousContentError(details=details)
    raise PrivacyViolationError(details=details)


def _require_str(value: object, boundary: Boundary) -> str:
    if not isinstance(value, str):
        _emit(boundary, "rejected_type", DetectionReport.empty())
        raise AmbiguousContentError(details={"boundary": str(boundary)})
    return value


def _sanitize(text: object, boundary: Boundary, service: PrivacyService) -> SanitizedText:
    raw = _require_str(text, boundary)
    result = service.redact(raw)
    if result.report.has_ambiguous:
        _reject(boundary, result.report, ambiguous=True)
    if service.detect(result.text).has_findings:  # redaction must be complete and idempotent
        _reject(boundary, result.report, ambiguous=True)
    if result.report.has_findings and not PLACEHOLDER_RE.sub("", result.text).strip(" \t\n.,:;-"):
        _reject(boundary, result.report, ambiguous=True)  # nothing left but identifiers
    _emit(boundary, "redacted" if result.report.has_findings else "clean", result.report)
    return SanitizedText(result.text, result.report, boundary, _GUARD_TOKEN)


def guard_investor_question(
    text: object, *, service: PrivacyService = default_service
) -> SanitizedText:
    """Boundary 1: before an investor question is persisted or processed."""
    return _sanitize(text, Boundary.INVESTOR_QUESTION, service)


def guard_review_text(text: object, *, service: PrivacyService = default_service) -> SanitizedText:
    """Boundary 2: before a review is persisted or processed."""
    return _sanitize(text, Boundary.REVIEW, service)


def _reject_any(obj: T, boundary: Boundary, service: PrivacyService) -> T:
    report = service.scan_structure(obj)
    if report.has_findings:
        _reject(boundary, report, ambiguous=report.has_ambiguous)
    _emit(boundary, "clean", report)
    return obj


def guard_agent_state(state: T, *, service: PrivacyService = default_service) -> T:
    """Boundary 3: before structured agent state is created (nested; keys and values)."""
    return _reject_any(state, Boundary.AGENT_STATE, service)


def guard_llm_request(messages: T, *, service: PrivacyService = default_service) -> T:
    """Boundary 4: immediately before any external LLM request."""
    return _reject_any(messages, Boundary.LLM_REQUEST, service)


def guard_mcp_payload(payload: T, *, service: PrivacyService = default_service) -> T:
    """Boundary 6: immediately before an MCP tool payload is executed."""
    return _reject_any(payload, Boundary.MCP_PAYLOAD, service)


def guard_human_edit(text: object, *, service: PrivacyService = default_service) -> SanitizedText:
    """Boundary 7: before a human edit is accepted. Edits containing identifiers are rejected
    (not silently redacted) so the editor sees and removes them."""
    raw = _require_str(text, Boundary.HUMAN_EDIT)
    report = service.detect(raw)
    if report.has_findings:
        _reject(Boundary.HUMAN_EDIT, report, ambiguous=report.has_ambiguous)
    _emit(Boundary.HUMAN_EDIT, "clean", report)
    return SanitizedText(raw, report, Boundary.HUMAN_EDIT, _GUARD_TOKEN)


def guard_log_value(value: object) -> bool:
    """Boundary 5: may this single value be written to a log line? (Delegates to the logger's
    own check, which every structured log field passes through.)"""
    return is_loggable_value(value)
