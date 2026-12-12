"""Phase 11: the Settings/Overview "Weekly scheduler" readiness item is derived from persisted
``scheduler_runs`` evidence, never from configuration, and never hard-codes success."""

from __future__ import annotations

from types import SimpleNamespace

from groww_capstone.ui import readmodels as rm


def _settings(platform: str = "none") -> SimpleNamespace:
    return SimpleNamespace(weekly_schedule_platform=platform)


def _run(source: str, status: str, week: str = "2026-W50", reason: str | None = None) -> dict:
    return {"trigger_source": source, "status": status, "iso_week": week, "reason_code": reason,
            "claimed_at": "2026-12-14T03:30:05Z"}


def _sched(*runs: dict, schema_ready: bool = True) -> dict:
    return {"schema_ready": schema_ready, "recent_runs": list(runs)}


def test_no_evidence_is_offline_tested_not_not_implemented() -> None:
    item = rm.scheduler_health(_settings(), None)
    assert item.state is rm.HealthState.OFFLINE_TESTED
    assert "Implementation available" in item.detail


def test_declared_platform_without_runs_is_never_verified() -> None:
    item = rm.scheduler_health(_settings("container_cron"), _sched())
    assert item.state is rm.HealthState.CONFIGURED_UNVERIFIED
    assert "declaration only, not verified" in item.detail
    assert "no genuine scheduled execution recorded" in item.detail


def test_manual_and_fixture_runs_never_verify_the_trigger() -> None:
    item = rm.scheduler_health(_settings("container_cron"), _sched(
        _run("manual", "insufficient_data", "2026-W49", "no_live_data"),
        _run("evaluation", "awaiting_approval"), _run("test", "insufficient_data")))
    assert item.state is rm.HealthState.CONFIGURED_UNVERIFIED
    assert "last manual tick: 2026-W49 insufficient_data (no_live_data)" in item.detail
    assert "2 evaluation/test fixture run(s)" in item.detail


def test_genuine_scheduled_insufficient_data_run_is_reported_as_such() -> None:
    item = rm.scheduler_health(_settings("container_cron"), _sched(
        _run("scheduler", "insufficient_data", "2026-W50", "no_live_data")))
    assert item.state is rm.HealthState.LIVE_VERIFIED
    assert "genuine scheduled execution recorded" in item.detail
    assert "insufficient data — no pulse, no historical substitution" in item.detail


def test_genuine_scheduled_pulse_run() -> None:
    item = rm.scheduler_health(_settings("container_cron"), _sched(
        _run("scheduler", "awaiting_approval")))
    assert item.state is rm.HealthState.LIVE_VERIFIED and "awaiting_approval" in item.detail


def test_failed_scheduled_execution_is_an_error() -> None:
    item = rm.scheduler_health(_settings("container_cron"), _sched(
        _run("scheduler", "failed", reason="weekly_run_failed"), _run("scheduler",
                                                                       "insufficient_data")))
    assert item.state is rm.HealthState.FAILED and "FAILED" in item.detail


def test_running_scheduled_execution_is_not_verified_yet() -> None:
    item = rm.scheduler_health(_settings("container_cron"), _sched(_run("scheduler", "running")))
    assert item.state is rm.HealthState.CONFIGURED_UNVERIFIED and "in progress" in item.detail


def test_missing_schema_is_failed() -> None:
    item = rm.scheduler_health(_settings(), _sched(schema_ready=False))
    assert item.state is rm.HealthState.FAILED
