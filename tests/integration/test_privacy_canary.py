"""End-to-end privacy canary.

Synthetic sensitive values are injected through the investor-question and review-ingestion
boundaries (and attempted at the state, LLM, MCP, and human-edit boundaries). Afterwards the DB
file, every file the application created, the logs, captured agent state, captured outbound payloads,
and all error messages are scanned. No canary may appear anywhere. Canary values are never printed.
"""

from __future__ import annotations

import io
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fixtures.synthetic import CANARIES, spaced

from groww_capstone.errors import AppError, PrivacyViolationError
from groww_capstone.feedback.ingestion import import_reviews_csv
from groww_capstone.logging import configure_logging, log_event
from groww_capstone.models.common import new_id
from groww_capstone.models.domain import InvestorQuestion
from groww_capstone.models.enums import DatasetKind
from groww_capstone.privacy.guards import (
    guard_agent_state,
    guard_human_edit,
    guard_investor_question,
    guard_llm_request,
    guard_mcp_payload,
)
from groww_capstone.storage.db import Database
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import iso_week_label

NOW = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)


def _variants() -> list[str]:
    """Each canary in several spellings: raw, reformatted, repeated."""
    c = CANARIES
    return [
        f"My PAN is {c['pan']} and again {c['pan'].lower()}",
        f"aadhaar {spaced(c['aadhaar'])} / {c['aadhaar']}",
        f"refund to account {c['account']}",
        f"call +91 {c['phone'][:5]} {c['phone'][5:]} or {c['phone']}",
        f"the OTP is {c['otp']}, OTP {' '.join(c['otp'])}",
        f"email {c['email']} and upi {c['upi']}",
        f"card {spaced(c['card'])} was charged",
        "Mixed: " + ", ".join(f"{k} {v}" for k, v in c.items() if k not in ("otp",)),
    ]


def _needles() -> set[str]:
    needles = set()
    for value in CANARIES.values():
        needles.add(value)
        needles.add(value.lower())
        digits = "".join(ch for ch in value if ch.isdigit())
        if len(digits) >= 6:
            needles.add(digits)
    return needles


def _assert_absent(blob: str, where: str) -> None:
    flattened = "".join(ch for ch in blob if ch.isalnum() or ch in "@.").lower()
    leaked = [n for n in _needles() if n.lower() in blob.lower() or n.lower() in flattened]
    assert not leaked, f"{len(leaked)} canary value(s) leaked into {where}"  # values not printed


def test_no_canary_survives_any_boundary(tmp_path: Path, write_csv) -> None:
    app_dir = tmp_path / "runtime"
    log_file = app_dir / "logs" / "app.log"
    stream = io.StringIO()
    configure_logging("DEBUG", stream=stream, log_file=log_file)
    logger = logging.getLogger("groww_capstone.canary")
    db = Database(app_dir / "capstone.db")
    db.migrate()
    storage = Storage(db)

    errors: list[str] = []
    captured_state: list[object] = []
    outbound: list[object] = []

    # 1. Investor question boundary -> persistence.
    for text in _variants():
        try:
            safe = guard_investor_question(text)
        except AppError as exc:
            errors.append(str(exc) + repr(exc) + repr(exc.details))
            continue
        q = InvestorQuestion(
            question_id=new_id("qst"), text=safe.value, origin="synthetic_fixture",
            was_redacted=safe.was_redacted, redaction_counts=safe.report.as_safe_dict(),
            received_at=NOW, iso_week=iso_week_label(NOW.date()),
        )
        storage.questions.add(q)
        # 3. Agent state is built from sanitized data only.
        captured_state.append(guard_agent_state({"question_id": q.question_id, "text": q.text}))
        # 4. Outbound LLM request built from sanitized data passes; captured as "sent".
        outbound.append(guard_llm_request([{"role": "user", "content": q.text}]))

    # 2. Review ingestion boundary.
    rows = [
        {"reviewId": f"canary-{i}", "content": text, "score": "1", "at": "2026-09-15"}
        for i, text in enumerate(_variants())
    ]
    csv_path = write_csv(rows, name="untrusted_input.csv")
    result = import_reviews_csv(csv_path, storage=storage, dataset_kind=DatasetKind.HISTORICAL,
                                source_label="canary", now=NOW)
    assert result.rows_redacted >= 1

    # Raw values attempted directly at reject-only boundaries must be refused.
    raw = _variants()
    for guard, payload in (
        (guard_agent_state, {"text": raw[0]}),
        (guard_llm_request, [{"role": "user", "content": raw[3]}]),
        (guard_mcp_payload, {"documentId": "doc", "content": raw[5]}),
        (guard_human_edit, raw[1]),
    ):
        with pytest.raises(PrivacyViolationError) as exc:
            guard(payload)
        errors.append(str(exc.value) + repr(exc.value) + repr(exc.value.details))

    # A sanitized MCP payload built from stored data passes and is captured.
    stored = storage.reviews.list_between(DatasetKind.HISTORICAL,
                                          datetime(2026, 1, 1).date(), datetime(2026, 12, 31).date())
    outbound.append(guard_mcp_payload({"documentId": "doc-synthetic",
                                       "content": "\n".join(r.text for r in stored)}))

    # Logging boundary: application code tries to log raw content in fields.
    log_event(logger, "canary.attempt", reason=raw[0], status=raw[4], unknown_field=raw[2])
    logger.error("unstructured %s", raw[6])

    storage.close()  # checkpoint WAL into the main DB file
    for handler in logging.getLogger("groww_capstone").handlers:
        handler.flush()

    # ---------------------------------------------------------------- scans
    _assert_absent(stream.getvalue(), "stderr log stream")
    _assert_absent(log_file.read_text(encoding="utf-8"), "log file")
    for path in app_dir.rglob("*"):
        if path.is_file():
            _assert_absent(path.read_bytes().decode("utf-8", errors="ignore"), f"file {path.name}")
    for path in tmp_path.rglob("*"):  # nothing else written next to the untrusted input
        if path.is_file() and path != csv_path and app_dir not in path.parents:
            _assert_absent(path.read_bytes().decode("utf-8", errors="ignore"), f"file {path.name}")
    _assert_absent(repr(captured_state), "agent state")
    _assert_absent(repr(outbound), "outbound payloads")
    _assert_absent("\n".join(errors), "error messages")
    _assert_absent(result.model_dump_json(), "import summary")

    # Sanity: the canaries really were present in the untrusted input.
    _assert_present = csv_path.read_text(encoding="utf-8")
    assert any(n in _assert_present for n in _needles())
