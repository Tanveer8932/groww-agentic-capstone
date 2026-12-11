"""Centralized structured logging with an allowlist and privacy/secret checks.

Rules (docs/security.md §3):

* Application code logs only through :func:`log_event` with a dotted event name and allowlisted
  field names. Values must be scalars; strings must be short identifier-like tokens that pass the
  PII detector and the secret scanner. Anything else is withheld.
* Records that did not come from :func:`log_event` (third-party libraries, stray ``logger.info``
  calls) are written as ``log.unstructured_suppressed`` with only the logger name and level; their
  message is never written.
* Exceptions are written as ``error_type`` only — never their message or traceback.
* The formatter re-scans the final line for secrets and PII as defense in depth.
* Verbose third-party loggers and LangChain/LangSmith tracing are off by default.

Log redaction is not the primary privacy control: not logging content is.

Pattern adapted from ``groww-review-agent/src/groww_pulse/logging_setup.py`` (secret masking).
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import TextIO

from groww_capstone.privacy.detector import default_service

EVENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$")
_SAFE_STRING_RE = re.compile(r"^[A-Za-z0-9_.:\-/,=+ ]{0,200}$")
_HANDLER_MARK = "_groww_capstone_handler"

#: Field names that may appear in a log line. Add names here deliberately, never content fields.
ALLOWED_LOG_FIELDS: frozenset[str] = frozenset(
    {
        "boundary",
        "outcome",
        "finding_count",
        "categories",
        "error_type",
        "error_code",
        "component",
        "operation",
        "status",
        "count",
        "rows_read",
        "rows_imported",
        "rows_rejected",
        "rows_duplicate",
        "rows_redacted",
        "import_id",
        "run_id",
        "question_id",
        "review_id",
        "draft_id",
        "approval_id",
        "execution_id",
        "source_id",
        "dataset_kind",
        "iso_week",
        "schema_version",
        "migration",
        "duration_ms",
        "attempt",
        "mode",
        "app_env",
        "row_number",
        "reason",
        # Phase 7: approval and execution audit (codes and IDs only)
        "target_type",
        "action_type",
        "operator_kind",
        "revision",
        "authorization_id",
        "session_id",
        # Phase 8.1: safe provider diagnostics (HTTP status integer only)
        "http_status",
        # Phase 9: scheduler evidence (IDs, codes and counts only)
        "schedule_run_id",
        "slot_key",
        "decision",
        "weekly_run_id",
    }
)

THIRD_PARTY_LOGGERS = (
    "httpx",
    "httpcore",
    "urllib3",
    "groq",
    "openai",
    "anthropic",
    "langchain",
    "langchain_core",
    "langgraph",
    "langsmith",
    "fastembed",
    "onnxruntime",
    "mcp",
    "pypdf",
    "streamlit",
    "watchdog",
)

_TRACING_ENV_DEFAULTS = {
    "LANGCHAIN_TRACING_V2": "false",
    "LANGSMITH_TRACING": "false",
    "LANGCHAIN_VERBOSE": "false",
    "GROQ_LOG": "warning",
}

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bgsk_[A-Za-z0-9]{10,}"),  # Groq
    re.compile(r"\bsk-[A-Za-z0-9_\-]{10,}"),  # OpenAI/Anthropic style
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]{8,}"),
    re.compile(r"\bya29\.[A-Za-z0-9._\-]+"),  # Google access token
    re.compile(r"\b1//[A-Za-z0-9._\-]{10,}"),  # Google refresh token
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWT
    re.compile(
        r"(?i)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|secret)"
        r"\s*[:=]\s*\S+"
    ),
)


class _SecretRegistry:
    _MIN_LEN = 6

    def __init__(self) -> None:
        self._literals: set[str] = set()

    def register(self, values: Iterable[str]) -> None:
        self._literals.update(v for v in values if v and len(v) >= self._MIN_LEN)

    def contains_secret(self, text: str) -> bool:
        if any(lit in text for lit in self._literals):
            return True
        return any(p.search(text) for p in _SECRET_PATTERNS)

    def clear(self) -> None:
        self._literals.clear()


_secrets = _SecretRegistry()


def register_secrets(values: Iterable[str]) -> None:
    """Register literal secret values (API keys, tokens) that must never be logged."""
    _secrets.register(values)


def contains_secret(text: str) -> bool:
    return _secrets.contains_secret(text)


def is_loggable_value(value: object) -> bool:
    """True if ``value`` may appear in a log line as a field value."""
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, Enum):
        value = str(value.value)
    if isinstance(value, int | float):
        try:
            return not default_service.scan_structure(value).has_findings
        except Exception:  # noqa: BLE001 - fail closed
            return False
    if isinstance(value, str):
        if not _SAFE_STRING_RE.match(value) or _secrets.contains_secret(value):
            return False
        try:
            return not default_service.detect(value).has_findings
        except Exception:  # noqa: BLE001 - fail closed
            return False
    return False


WITHHELD = "[withheld]"


def _sanitize_fields(fields: dict[str, object]) -> tuple[dict[str, object], int]:
    safe: dict[str, object] = {}
    dropped = 0
    for key, value in fields.items():
        if key not in ALLOWED_LOG_FIELDS:
            dropped += 1
            continue
        if isinstance(value, Enum):
            value = value.value
        safe[key] = value if is_loggable_value(value) else WITHHELD
    return safe, dropped


def log_event(
    logger: logging.Logger, event: str, *, level: int = logging.INFO, **fields: object
) -> None:
    """Write a structured, privacy-checked event."""
    if not EVENT_NAME_RE.match(event):
        event = "log.invalid_event_name"
        fields = {}
    safe, dropped = _sanitize_fields(fields)
    logger.log(level, event, extra={"_gc_event": event, "_gc_fields": safe, "_gc_dropped": dropped})


class SafeJsonFormatter(logging.Formatter):
    """Emits only structured events; suppresses unstructured messages and exception text."""

    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, "_gc_event", None)
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name if _SAFE_STRING_RE.match(record.name) else "unknown",
        }
        if event is None:
            payload["event"] = "log.unstructured_suppressed"
        else:
            payload["event"] = event
            payload["fields"] = getattr(record, "_gc_fields", {})
            dropped = getattr(record, "_gc_dropped", 0)
            if dropped:
                payload["dropped_fields"] = dropped
        if record.exc_info and record.exc_info[0] is not None:
            payload["error_type"] = record.exc_info[0].__name__
        line = json.dumps(payload, ensure_ascii=True, default=lambda _: WITHHELD)
        if _secrets.contains_secret(line) or default_service.detect(line).has_findings:
            return json.dumps(
                {"ts": payload["ts"], "level": record.levelname, "event": "log.line_withheld"}
            )
        return line


def configure_logging(
    level: str | int = "INFO",
    *,
    stream: TextIO | None = None,
    log_file: Path | None = None,
) -> logging.Logger:
    """Configure the ``groww_capstone`` logger (idempotent) and quiet third-party loggers."""
    for key, default in _TRACING_ENV_DEFAULTS.items():
        os.environ.setdefault(key, default)
    for name in THIRD_PARTY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    app_logger = logging.getLogger("groww_capstone")
    app_logger.setLevel(level if isinstance(level, int) else level.upper())
    app_logger.propagate = False
    for handler in list(app_logger.handlers):
        if getattr(handler, _HANDLER_MARK, False):
            app_logger.removeHandler(handler)
            handler.close()

    handlers: list[logging.Handler] = [logging.StreamHandler(stream or sys.stderr)]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    for handler in handlers:
        handler.setFormatter(SafeJsonFormatter())
        setattr(handler, _HANDLER_MARK, True)
        app_logger.addHandler(handler)

    # Third-party records that reach the root logger are formatted safely too.
    root = logging.getLogger()
    if not any(getattr(h, _HANDLER_MARK, False) for h in root.handlers):
        root_handler = logging.StreamHandler(stream or sys.stderr)
        root_handler.setFormatter(SafeJsonFormatter())
        root_handler.setLevel(logging.WARNING)
        setattr(root_handler, _HANDLER_MARK, True)
        root.addHandler(root_handler)
    return app_logger
