"""Configuration: offline defaults, secrets, OneDrive guard, live-mode requirements."""

from __future__ import annotations

from pathlib import Path

import pytest

from groww_capstone.config import (
    ExternalActionMode,
    ReviewMode,
    Settings,
    is_inside_onedrive,
    load_settings,
)
from groww_capstone.errors import ConfigError


def test_offline_defaults_need_no_credentials(clean_env: Path) -> None:
    s = load_settings()
    assert s.groq_api_key is None and s.mcp_bearer_token is None
    assert s.external_action_mode is ExternalActionMode.DISABLED
    assert s.review_mode is ReviewMode.HISTORICAL
    assert s.app_timezone == "Asia/Kolkata"
    assert 0 <= s.max_retrieval_retries <= 3
    assert s.resolved_database_url.startswith("sqlite:///")
    assert s.resolved_runtime_dir == clean_env.resolve()


def test_secrets_never_appear_in_repr_or_summary(clean_env: Path, monkeypatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_syntheticConfigKey123456")
    monkeypatch.setenv("MCP_BEARER_TOKEN", "synthetic-bearer-token-xyz")
    s = load_settings()
    summary = s.safe_summary()
    blob = repr(s) + str(s) + str(summary)
    assert "gsk_syntheticConfigKey123456" not in blob
    assert "synthetic-bearer-token-xyz" not in blob
    assert summary["groq_api_key_set"] is True and summary["mcp_bearer_token_set"] is True


def test_live_external_actions_require_https_endpoint_and_token(clean_env: Path, monkeypatch) -> None:
    monkeypatch.setenv("EXTERNAL_ACTION_MODE", "live")
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "MCP_ENDPOINT" in str(exc.value)
    monkeypatch.setenv("MCP_ENDPOINT", "http://mcp.example.test/")
    monkeypatch.setenv("MCP_BEARER_TOKEN", "synthetic-token-value")
    with pytest.raises(ConfigError):
        load_settings()
    monkeypatch.setenv("MCP_ENDPOINT", "https://mcp.example.test/")
    assert load_settings().external_action_mode is ExternalActionMode.LIVE


def test_dry_run_mode_needs_no_credentials(clean_env: Path, monkeypatch) -> None:
    monkeypatch.setenv("EXTERNAL_ACTION_MODE", "dry_run")
    assert load_settings().external_action_mode is ExternalActionMode.DRY_RUN


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("EXTERNAL_ACTION_MODE", "send_everything"),
        ("MAX_RETRIEVAL_RETRIES", "10"),
        ("APP_TIMEZONE", "Mars/Olympus"),
        ("HISTORICAL_AS_OF_WEEK", "2026-38"),
        ("HISTORICAL_AS_OF_WEEK", "2025-W53"),  # 2025 has only 52 ISO weeks
        ("DATABASE_URL", "mysql://x"),
        ("MCP_ENDPOINT", "https://user:pw@mcp.example.test/"),
        ("LOG_LEVEL", "LOUD"),
    ],
)
def test_invalid_values_raise_config_error_without_echo(
    clean_env: Path, monkeypatch, var: str, value: str
) -> None:
    monkeypatch.setenv(var, value)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    if len(value) > 3:
        assert value not in str(exc.value)  # inputs are never echoed


def test_historical_week_is_normalised(clean_env: Path, monkeypatch) -> None:
    monkeypatch.setenv("HISTORICAL_AS_OF_WEEK", "2026-w38")
    assert load_settings().historical_as_of_week == "2026-W38"


def test_runtime_dir_inside_onedrive_is_refused(clean_env: Path, monkeypatch, tmp_path) -> None:
    fake_onedrive = tmp_path / "OneDrive"
    monkeypatch.setenv("OneDrive", str(fake_onedrive))
    monkeypatch.setenv("RUNTIME_DATA_DIR", str(fake_onedrive / "capstone"))
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "OneDrive" in str(exc.value)
    monkeypatch.setenv("ALLOW_ONEDRIVE_RUNTIME", "true")
    assert load_settings().runtime_dir_in_onedrive is True


def test_default_runtime_dir_is_outside_onedrive(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("RUNTIME_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    s = Settings()
    assert s.runtime_data_dir is None
    assert not is_inside_onedrive(s.resolved_runtime_dir)


def test_settings_are_immutable(clean_env: Path) -> None:
    s = load_settings()
    with pytest.raises(Exception):  # noqa: B017 - pydantic frozen model error
        s.external_action_mode = ExternalActionMode.LIVE  # type: ignore[misc]


def test_postgres_url_is_accepted_by_config_but_not_implemented(clean_env, monkeypatch) -> None:
    from groww_capstone.errors import UnsupportedBackendError
    from groww_capstone.storage.factory import open_storage

    monkeypatch.setenv("DATABASE_URL", "postgresql://db.example.test/capstone")
    s = load_settings()
    with pytest.raises(UnsupportedBackendError):
        open_storage(s)
