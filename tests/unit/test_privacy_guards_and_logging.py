"""Boundary guards, safe logging, and safe errors."""

from __future__ import annotations

import io
import json
import logging

import pytest
from fixtures.synthetic import SYNTH_AADHAAR, SYNTH_EMAIL, SYNTH_OTP, SYNTH_PAN, SYNTH_PHONE

from groww_capstone.errors import (
    AmbiguousContentError,
    AppError,
    PrivacyViolationError,
    StorageError,
    safe_error_fields,
)
from groww_capstone.logging import (
    configure_logging,
    contains_secret,
    is_loggable_value,
    log_event,
    register_secrets,
)
from groww_capstone.privacy.guards import (
    Boundary,
    SanitizedText,
    guard_agent_state,
    guard_human_edit,
    guard_investor_question,
    guard_llm_request,
    guard_log_value,
    guard_mcp_payload,
    guard_review_text,
)


# ------------------------------------------------------------------ sanitizing guards
def test_question_guard_redacts_and_reports_counts_only() -> None:
    result = guard_investor_question(f"My PAN {SYNTH_PAN}, why is my SIP failing?")
    assert isinstance(result, SanitizedText)
    assert result.value == "My PAN [PAN], why is my SIP failing?"
    assert result.was_redacted
    assert result.report.as_safe_dict() == {"PAN": 1}
    assert SYNTH_PAN not in repr(result)


def test_review_guard_clean_text_passes_unchanged() -> None:
    text = "App crashes when I open the SIP page."
    result = guard_review_text(text)
    assert result.value == text and not result.was_redacted
    assert result.boundary is Boundary.REVIEW


@pytest.mark.parametrize("guard", [guard_investor_question, guard_review_text])
def test_sanitizing_guards_reject_ambiguous_or_identifier_only(guard) -> None:
    with pytest.raises(AmbiguousContentError):
        guard("ref 1234567890123456789012 please")
    with pytest.raises(AmbiguousContentError):
        guard(f"{SYNTH_PHONE}")
    with pytest.raises(AmbiguousContentError):
        guard(12345)  # not a string


def test_sanitized_text_cannot_be_forged() -> None:
    from groww_capstone.privacy.detector import DetectionReport

    with pytest.raises(TypeError):
        SanitizedText("raw", DetectionReport.empty(), Boundary.REVIEW)


@pytest.mark.parametrize("guard", [guard_agent_state, guard_llm_request, guard_mcp_payload])
def test_reject_guards_scan_nested_values_and_keys(guard) -> None:
    clean = {"messages": [{"role": "user", "content": "What is an exit load?"}], "k": 3}
    assert guard(clean) is clean
    with pytest.raises(PrivacyViolationError) as exc:
        guard({"messages": [{"role": "user", "content": f"otp is {SYNTH_OTP}"}]})
    assert SYNTH_OTP not in str(exc.value)
    assert exc.value.details["categories"] == {"OTP": 1}
    with pytest.raises(PrivacyViolationError):
        guard({f"{SYNTH_EMAIL}": "value in key"})
    with pytest.raises(PrivacyViolationError):
        guard({"to": [int(SYNTH_PHONE)]})


def test_human_edit_with_identifier_is_rejected_not_redacted() -> None:
    assert guard_human_edit("Updated wording, no identifiers.").value.startswith("Updated")
    with pytest.raises(PrivacyViolationError) as exc:
        guard_human_edit(f"Please call {SYNTH_PHONE}")
    assert SYNTH_PHONE not in str(exc.value) and SYNTH_PHONE not in repr(exc.value)


# ------------------------------------------------------------------ errors
def test_app_errors_have_safe_messages_and_filtered_details() -> None:
    err = PrivacyViolationError(details={"categories": {"PAN": 1}, "raw": object(), "x y": 1})
    assert str(err).startswith("[PRIVACY_UNSAFE_CONTENT]")
    assert err.details == {"categories": {"PAN": 1}}
    assert "PrivacyViolationError(code=PRIVACY_UNSAFE_CONTENT)" == repr(err)


def test_safe_error_fields_never_include_message() -> None:
    third_party = ValueError(f"request body had {SYNTH_AADHAAR}")
    fields = safe_error_fields(third_party)
    assert fields == {"error_type": "ValueError"}
    assert safe_error_fields(StorageError()) == {
        "error_type": "StorageError",
        "error_code": "STORAGE_ERROR",
    }
    assert isinstance(StorageError(), AppError)


# ------------------------------------------------------------------ logging
@pytest.fixture
def log_stream() -> io.StringIO:
    stream = io.StringIO()
    configure_logging("DEBUG", stream=stream)
    return stream


def _lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_log_event_allowlists_fields_and_withholds_sensitive_values(log_stream) -> None:
    logger = logging.getLogger("groww_capstone.test")
    log_event(
        logger,
        "test.event",
        status="ok",
        count=3,
        reason=f"user typed {SYNTH_PAN}",  # allowlisted name, sensitive value
        question_text=f"otp {SYNTH_OTP}",  # not allowlisted
        review_id=SYNTH_PHONE,  # allowlisted name, identifier-shaped value
    )
    line = _lines(log_stream)[-1]
    assert line["event"] == "test.event"
    assert line["fields"] == {
        "status": "ok",
        "count": 3,
        "reason": "[withheld]",
        "review_id": "[withheld]",
    }
    assert line["dropped_fields"] == 1
    raw = log_stream.getvalue()
    for secret in (SYNTH_PAN, SYNTH_OTP, SYNTH_PHONE):
        assert secret not in raw


def test_unstructured_and_exception_messages_are_suppressed(log_stream) -> None:
    logger = logging.getLogger("groww_capstone.test")
    logger.warning("raw message with %s", SYNTH_EMAIL)
    try:
        raise RuntimeError(f"library echoed {SYNTH_AADHAAR}")
    except RuntimeError:
        logger.exception("failure")
    lines = _lines(log_stream)
    assert lines[-2]["event"] == "log.unstructured_suppressed"
    assert lines[-1]["error_type"] == "RuntimeError"
    raw = log_stream.getvalue()
    assert SYNTH_EMAIL not in raw and SYNTH_AADHAAR not in raw


def test_secrets_are_never_loggable(log_stream) -> None:
    register_secrets(["gsk_syntheticTestKey0123456789"])
    assert contains_secret("token gsk_syntheticTestKey0123456789")
    assert not is_loggable_value("Bearer abcdefghijklmnop")
    logger = logging.getLogger("groww_capstone.test")
    log_event(logger, "test.secret", status="gsk_syntheticTestKey0123456789")
    assert "gsk_syntheticTestKey0123456789" not in log_stream.getvalue()


def test_invalid_event_names_are_replaced(log_stream) -> None:
    log_event(logging.getLogger("groww_capstone.test"), f"Free text {SYNTH_PAN}", count=1)
    line = _lines(log_stream)[-1]
    assert line["event"] == "log.invalid_event_name" and "fields" in line
    assert SYNTH_PAN not in log_stream.getvalue()


def test_third_party_loggers_quiet_and_tracing_off(log_stream, monkeypatch) -> None:
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("groq").level == logging.WARNING
    import os

    assert os.environ.get("LANGCHAIN_TRACING_V2") == "false"


def test_guard_log_value_matches_logger_policy() -> None:
    assert guard_log_value("historical") and guard_log_value(42) and guard_log_value(None)
    assert not guard_log_value(f"{SYNTH_PHONE}")
    assert not guard_log_value(int(SYNTH_PHONE))
    assert not guard_log_value({"nested": 1})
    assert not guard_log_value("x" * 500)
