from __future__ import annotations

import csv
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from groww_capstone.storage.db import Database
from groww_capstone.storage.repositories import Storage

_ENV_VARS = (
    "APP_ENV", "LOG_LEVEL", "APP_TIMEZONE", "RUNTIME_DATA_DIR", "ALLOW_ONEDRIVE_RUNTIME",
    "DATABASE_URL", "LLM_PROVIDER", "LLM_MODEL", "GROQ_API_KEY", "EMBEDDING_MODEL",
    "RETRIEVAL_TOP_K", "RETRIEVAL_MIN_SCORE", "RETRIEVAL_DENSE_WEIGHT", "MAX_RETRIEVAL_RETRIES",
    "REVIEW_MODE", "HISTORICAL_AS_OF_WEEK", "MIN_REVIEWS_FOR_PULSE", "LIVE_DATA_MAX_AGE_DAYS",
    "EXTERNAL_ACTION_MODE", "MCP_ENDPOINT", "MCP_BEARER_TOKEN", "GOOGLE_DOCS_DOCUMENT_ID",
    "GMAIL_DRAFT_RECIPIENTS", "LLM_TIMEOUT_SECONDS", "LLM_MAX_REQUESTS_PER_RUN",
    "LLM_MAX_REPAIR_RETRIES", "LLM_MAX_OUTPUT_TOKENS", "RAG_USE_LLM",
    "SOURCE_FETCH_TIMEOUT_SECONDS", "SOURCE_MAX_RESPONSE_BYTES",
    "SOURCE_MIN_REQUEST_INTERVAL_SECONDS", "SOURCE_FETCH_MAX_ATTEMPTS", "SOURCE_FRESHNESS_DAYS",
    "RETRIEVAL_FUSION", "WEEKLY_USE_LLM",
    # Phase 7
    "OPERATOR_ACCOUNTS", "OPERATOR_SESSION_TTL_MINUTES", "OPERATOR_LOCKOUT_THRESHOLD",
    "APPROVAL_REQUEST_TTL_HOURS", "ACTION_AUTHORIZATION_TTL_HOURS", "MCP_TIMEOUT_SECONDS",
    "MCP_CONNECT_TIMEOUT_SECONDS", "MCP_HANDSHAKE_RETRIES",
    # Phase 10
    "APP_ACCESS_MODE",
)


@pytest.fixture
def clean_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No inherited config; cwd without a .env; runtime dir in a temp folder."""
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("RUNTIME_DATA_DIR", str(runtime))
    return runtime


@pytest.fixture
def storage(tmp_path: Path) -> Iterator[Storage]:
    db = Database(tmp_path / "test.db")
    db.migrate()
    s = Storage(db)
    yield s
    s.close()


@pytest.fixture
def write_csv(tmp_path: Path):
    def _write(rows: list[dict[str, str]], name: str = "reviews.csv",
               header: list[str] | None = None) -> Path:
        path = tmp_path / name
        fields = header or ["reviewId", "content", "score", "at"]
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        return path

    return _write


@pytest.fixture(autouse=True)
def _reset_app_logger() -> Iterator[None]:
    yield
    for logger in (logging.getLogger("groww_capstone"), logging.getLogger()):
        for handler in list(logger.handlers):
            if getattr(handler, "_groww_capstone_handler", False):
                logger.removeHandler(handler)
                handler.close()
