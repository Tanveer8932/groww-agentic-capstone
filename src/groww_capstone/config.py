"""Validated application configuration (pydantic-settings).

* Secrets are ``SecretStr``; :meth:`Settings.safe_summary` exposes only whether they are set.
* Offline by default: no credential is required unless ``EXTERNAL_ACTION_MODE=live``.
* External actions default to ``disabled``.
* The runtime data directory defaults to a location **outside OneDrive**; a runtime directory
  inside OneDrive is refused unless ``ALLOW_ONEDRIVE_RUNTIME=true`` (SQLite file-locking risk).

Pattern adapted from ``groww-review-agent/src/groww_pulse/config.py``.
"""

from __future__ import annotations

import os
import re
import sys
from datetime import date
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from groww_capstone.errors import ConfigError

APP_DIR_NAME = "groww-agentic-capstone"


class AppEnv(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class ReviewMode(StrEnum):
    HISTORICAL = "historical"
    LIVE = "live"


class ExternalActionMode(StrEnum):
    DISABLED = "disabled"
    DRY_RUN = "dry_run"
    LIVE = "live"


class AppAccessMode(StrEnum):
    """Phase 10: who may open the dashboard at all (independent of approval permissions)."""

    OPEN = "open"          # local development: every page is reachable without sign-in
    OPERATOR = "operator"  # deployment: every page requires an OPERATOR_ACCOUNTS sign-in


class LlmProvider(StrEnum):
    GROQ = "groq"
    FAKE = "fake"  # deterministic offline provider (tests and smoke runs only)


class FusionMethod(StrEnum):
    WEIGHTED = "weighted"  # dense_weight * dense + (1 - dense_weight) * normalized BM25
    RRF = "rrf"  # reciprocal rank fusion


# ------------------------------------------------------------------ OneDrive detection
def onedrive_roots() -> list[Path]:
    roots = []
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        value = os.environ.get(var)
        if value:
            roots.append(Path(value).resolve())
    return roots


def is_inside_onedrive(path: Path) -> bool:
    resolved = path.expanduser().resolve()
    for root in onedrive_roots():
        if resolved == root or root in resolved.parents:
            return True
    return any(part.lower().startswith("onedrive") for part in resolved.parts)


def default_runtime_data_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / APP_DIR_NAME
        return Path.home() / "AppData" / "Local" / APP_DIR_NAME
    base = os.environ.get("XDG_DATA_HOME")
    return (Path(base) if base else Path.home() / ".local" / "share") / APP_DIR_NAME


_ISO_WEEK_RE = re.compile(r"^\d{4}-W(0[1-9]|[1-4]\d|5[0-3])$")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        hide_input_in_errors=True,
        frozen=True,
    )

    # ---- application
    app_env: AppEnv = AppEnv.DEVELOPMENT
    log_level: Annotated[str, Field(pattern=r"^(?i:DEBUG|INFO|WARNING|ERROR|CRITICAL)$")] = "INFO"
    app_timezone: str = "Asia/Kolkata"
    runtime_data_dir: Path | None = None
    allow_onedrive_runtime: bool = False
    database_url: str | None = None

    # ---- LLM (not called in Phase 2)
    llm_provider: LlmProvider = LlmProvider.GROQ
    llm_model: Annotated[str, Field(min_length=1, max_length=200)] = "openai/gpt-oss-120b"
    groq_api_key: SecretStr | None = None

    # ---- LLM limits (Phase 3; no live requests are made in Phase 3)
    llm_timeout_seconds: Annotated[float, Field(gt=0, le=120)] = 30.0
    llm_max_requests_per_run: Annotated[int, Field(ge=0, le=20)] = 6
    llm_max_repair_retries: Annotated[int, Field(ge=0, le=2)] = 1
    llm_max_output_tokens: Annotated[int, Field(ge=64, le=4000)] = 800
    rag_use_llm: bool = False  # deterministic planner/drafter unless explicitly enabled
    weekly_use_llm: bool = False  # Phase 5: deterministic weekly agents unless explicitly enabled

    # ---- official sources (Phase 3)
    source_fetch_timeout_seconds: Annotated[float, Field(gt=0, le=60)] = 15.0
    source_max_response_bytes: Annotated[int, Field(ge=10_000, le=10_000_000)] = 3_000_000
    source_min_request_interval_seconds: Annotated[float, Field(ge=0, le=60)] = 2.0
    source_fetch_max_attempts: Annotated[int, Field(ge=1, le=3)] = 2
    source_freshness_days: Annotated[int, Field(ge=1, le=365)] = 30

    # ---- retrieval (Phase 3)
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    retrieval_top_k: Annotated[int, Field(ge=1, le=50)] = 6
    retrieval_min_score: Annotated[float, Field(ge=0.0, le=1.0)] = 0.5
    retrieval_dense_weight: Annotated[float, Field(ge=0.0, le=1.0)] = 0.5
    retrieval_fusion: FusionMethod = FusionMethod.WEIGHTED
    max_retrieval_retries: Annotated[int, Field(ge=0, le=3)] = 2

    # ---- reviews
    review_mode: ReviewMode = ReviewMode.HISTORICAL
    historical_as_of_week: str | None = None
    min_reviews_for_pulse: Annotated[int, Field(ge=1, le=10_000)] = 10
    live_data_max_age_days: Annotated[int, Field(ge=1, le=90)] = 14

    # ---- weekly scheduling (Phase 9). The tick entry point is invoked by an EXTERNAL trigger;
    # nothing here starts a scheduler. ``weekly_schedule_platform`` is a *declaration* only and is
    # never shown as verified: evidence is a persisted scheduler_runs row.
    weekly_schedule_weekday: Annotated[int, Field(ge=1, le=7)] = 1  # ISO weekday, 1 = Monday
    weekly_schedule_time: str = "09:00"  # HH:MM in weekly_schedule_timezone
    weekly_schedule_timezone: str = "Asia/Kolkata"
    weekly_schedule_lease_minutes: Annotated[int, Field(ge=5, le=240)] = 45
    weekly_schedule_max_attempts: Annotated[int, Field(ge=1, le=5)] = 3
    weekly_schedule_platform: str = "none"  # none | container_cron | railway_cron (declared only)

    # ---- external actions (Phase 7)
    external_action_mode: ExternalActionMode = ExternalActionMode.DISABLED
    mcp_endpoint: str | None = None
    mcp_bearer_token: SecretStr | None = None
    google_docs_document_id: SecretStr | None = None
    gmail_draft_recipients: SecretStr | None = None
    mcp_timeout_seconds: Annotated[float, Field(gt=0, le=120)] = 30.0
    mcp_connect_timeout_seconds: Annotated[float, Field(gt=0, le=30)] = 5.0
    mcp_handshake_retries: Annotated[int, Field(ge=0, le=3)] = 2  # never applied to tools/call
    # ---- human approval (Phase 7)
    #: Comma-separated ``operator_id:pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>`` entries.
    #: Generate a hash with ``python -m groww_capstone.jobs.approvals hash-password``.
    operator_accounts: SecretStr | None = None
    operator_session_ttl_minutes: Annotated[int, Field(ge=5, le=720)] = 60
    operator_lockout_threshold: Annotated[int, Field(ge=3, le=20)] = 5
    #: Phase 10 deployment access protection for the whole application (not only approvals).
    app_access_mode: AppAccessMode = AppAccessMode.OPEN
    approval_request_ttl_hours: Annotated[int, Field(ge=1, le=720)] = 168
    action_authorization_ttl_hours: Annotated[int, Field(ge=1, le=168)] = 24

    # ------------------------------------------------------------------ validators
    @field_validator(
        "runtime_data_dir",
        "database_url",
        "historical_as_of_week",
        "mcp_endpoint",
        "groq_api_key",
        "mcp_bearer_token",
        "google_docs_document_id",
        "gmail_draft_recipients",
        "operator_accounts",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("app_timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("unknown IANA timezone") from exc
        return value

    @field_validator("weekly_schedule_timezone")
    @classmethod
    def _valid_schedule_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("unknown IANA timezone") from exc
        return value

    @field_validator("weekly_schedule_time")
    @classmethod
    def _valid_schedule_time(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise ValueError("expected HH:MM (24-hour)")
        return value

    @field_validator("weekly_schedule_platform")
    @classmethod
    def _valid_schedule_platform(cls, value: str) -> str:
        value = value.strip().lower() or "none"
        if value not in {"none", "container_cron", "railway_cron"}:
            raise ValueError("expected none, container_cron or railway_cron")
        return value

    @field_validator("historical_as_of_week")
    @classmethod
    def _valid_week(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().upper()
        if not _ISO_WEEK_RE.match(value):
            raise ValueError("expected an ISO week like 2026-W38")
        year, week = int(value[:4]), int(value[6:])
        date.fromisocalendar(year, week, 1)  # raises for W53 in 52-week years
        return value

    @field_validator("database_url")
    @classmethod
    def _valid_db_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith(("sqlite:///", "postgresql://", "postgres://")):
            raise ValueError("DATABASE_URL must start with sqlite:/// or postgresql://")
        return value

    @field_validator("mcp_endpoint")
    @classmethod
    def _valid_mcp_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ValueError("MCP_ENDPOINT must be an http(s) URL")
        if parts.username or parts.password:
            raise ValueError("MCP_ENDPOINT must not embed credentials")
        return value

    @model_validator(mode="after")
    def _cross_checks(self) -> Settings:
        if self.runtime_data_dir is not None and not self.allow_onedrive_runtime:
            if is_inside_onedrive(self.runtime_data_dir):
                raise ValueError(
                    "RUNTIME_DATA_DIR is inside OneDrive (SQLite locking risk); choose another "
                    "directory or set ALLOW_ONEDRIVE_RUNTIME=true"
                )
        if self.external_action_mode is ExternalActionMode.LIVE:
            if not self.mcp_endpoint or self.mcp_bearer_token is None:
                raise ValueError("EXTERNAL_ACTION_MODE=live requires MCP_ENDPOINT and MCP_BEARER_TOKEN")
            if urlsplit(self.mcp_endpoint).scheme != "https":
                raise ValueError("EXTERNAL_ACTION_MODE=live requires an https MCP_ENDPOINT")
        return self

    # ------------------------------------------------------------------ derived
    @property
    def resolved_runtime_dir(self) -> Path:
        return (self.runtime_data_dir or default_runtime_data_dir()).expanduser().resolve()

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.resolved_runtime_dir / 'capstone.db').as_posix()}"

    @property
    def snapshot_dir(self) -> Path:
        return self.resolved_runtime_dir / "sources" / "snapshots"

    @property
    def index_dir(self) -> Path:
        return self.resolved_runtime_dir / "index"

    @property
    def model_cache_dir(self) -> Path:
        return self.resolved_runtime_dir / "models"

    @property
    def runtime_dir_in_onedrive(self) -> bool:
        return is_inside_onedrive(self.resolved_runtime_dir)

    def secret_values(self) -> list[str]:
        secrets = [self.groq_api_key, self.mcp_bearer_token, self.google_docs_document_id,
                   self.operator_accounts]
        values = [s.get_secret_value() for s in secrets if s is not None]
        if self.gmail_draft_recipients is not None:
            values.extend(
                v.strip() for v in self.gmail_draft_recipients.get_secret_value().split(",")
            )
        return [v for v in values if v]

    def safe_summary(self) -> dict[str, object]:
        """Non-secret view for UI/diagnostics. Secrets appear only as booleans."""
        return {
            "app_env": self.app_env.value,
            "log_level": self.log_level.upper(),
            "app_timezone": self.app_timezone,
            "runtime_dir_in_onedrive": self.runtime_dir_in_onedrive,
            "database_backend": self.resolved_database_url.split(":", 1)[0],
            "llm_provider": self.llm_provider.value,
            "llm_model": self.llm_model,
            "groq_api_key_set": self.groq_api_key is not None,
            "embedding_model": self.embedding_model,
            "retrieval_top_k": self.retrieval_top_k,
            "max_retrieval_retries": self.max_retrieval_retries,
            "retrieval_fusion": self.retrieval_fusion.value,
            "rag_use_llm": self.rag_use_llm,
            "weekly_use_llm": self.weekly_use_llm,
            "review_mode": self.review_mode.value,
            "historical_as_of_week": self.historical_as_of_week,
            "min_reviews_for_pulse": self.min_reviews_for_pulse,
            "weekly_schedule_weekday": self.weekly_schedule_weekday,
            "weekly_schedule_time": self.weekly_schedule_time,
            "weekly_schedule_timezone": self.weekly_schedule_timezone,
            "weekly_schedule_platform": self.weekly_schedule_platform,
            "external_action_mode": self.external_action_mode.value,
            "mcp_endpoint_set": self.mcp_endpoint is not None,
            "mcp_bearer_token_set": self.mcp_bearer_token is not None,
            "google_docs_destination_set": self.google_docs_document_id is not None,
            "gmail_destination_set": self.gmail_draft_recipients is not None,
            "operator_accounts_set": self.operator_accounts is not None,
            "app_access_mode": self.app_access_mode.value,
        }

    def __repr__(self) -> str:
        return "Settings(<redacted; use safe_summary()>)"

    __str__ = __repr__


def load_settings(**overrides: Any) -> Settings:
    """Build settings; validation failures become a :class:`ConfigError` with field names only."""
    try:
        settings = Settings(**overrides)
    except ValidationError as exc:
        problems = set()
        for err in exc.errors(include_input=False, include_url=False):
            loc = ".".join(str(p) for p in err["loc"])
            # Field-level: name only. Model-level messages are our own constant strings.
            problems.add(loc if loc else str(err["msg"]).removeprefix("Value error, "))
        raise ConfigError(
            "Application configuration is invalid: " + "; ".join(sorted(problems))[:400]
        ) from None
    from groww_capstone.logging import register_secrets

    register_secrets(settings.secret_values())
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
