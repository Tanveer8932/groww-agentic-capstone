"""Phase 8.1 — Approval Center execution UX and concurrency regressions.

Covers the live incident of 2026-12-10: a GOOGLE_TOKEN_REFRESH_FAILED Docs append, and a
concurrent Streamlit rerun that rendered a stale ``reserved`` snapshot next to a
``duplicate_execution_refused`` message. Offline only: the page is never driven into a live
``tools/call``; live behaviour is exercised through the gateway with the in-process fake server.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest
from fixtures.phase7 import Approvals, FakeMcpServer, phase7_settings
from integration.test_phase8_ui import (  # noqa: F401  (pytest fixtures)
    _at,
    _q,
    button,
    loaded,
    operator_env,
    rendered,
    signin,
)

from groww_capstone.approvals.service import _blocked
from groww_capstone.delivery.contract import GOOGLE_AUTH_CODES, execution_guidance
from groww_capstone.delivery.gateway import (
    IN_FLIGHT_STATUSES,
    DeliveryGateway,
    execution_nonce,
    in_flight,
)
from groww_capstone.errors import AppError
from groww_capstone.models.enums import ActionType, TargetType

ROOT = Path(__file__).resolve().parents[2]
DOCS = ActionType.GOOGLE_DOCS_APPEND


class _ProcessStillRunning(BaseException):  # noqa: N818
    """Simulates a script thread that is still inside gw.execute (row stays ``reserved``)."""


def _authorized(ap: Approvals, mode: str = "live", server: FakeMcpServer | None = None
                ) -> tuple[Any, DeliveryGateway, str]:
    op = ap.login()
    ap.approve(op, TargetType.WEEKLY_PULSE, ap.run_id)
    gw = ap.gateway_for(phase7_settings(mode), server)
    pv = gw.preview(op, ap.run_id, DOCS)
    aid = gw.authorize(op, ap.run_id, DOCS,
                       expected_payload_sha256=pv.payload.payload_sha256)  # type: ignore[union-attr]
    return op, gw, aid


def _live_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXTERNAL_ACTION_MODE", "live")
    monkeypatch.setenv("MCP_ENDPOINT", "https://mcp.synthetic.invalid/")
    monkeypatch.setenv("MCP_BEARER_TOKEN", "synthetic-token-not-real-123456")


# ------------------------------------------------------------------ pure helpers
def test_token_refresh_guidance_is_actionable_and_says_nothing_was_written() -> None:
    hint = execution_guidance("GOOGLE_TOKEN_REFRESH_FAILED")
    assert hint is not None
    assert "nothing was written" in hint and "Re-authorize" in hint
    assert "mcp-smoke" in hint and "retried automatically" in hint
    for code in GOOGLE_AUTH_CODES:
        assert execution_guidance(code), code
    assert execution_guidance(None) is None and execution_guidance("http_400") is None
    assert "Nothing new was sent" in (execution_guidance("duplicate_execution_refused") or "")


def test_in_flight_and_nonce_follow_the_ledger() -> None:
    rows = [{"status": s} for s in ("dry_run_completed", "failed", "reserved", "executing",
                                    "succeeded", "outcome_unknown")]
    assert IN_FLIGHT_STATUSES == {"reserved", "executing"}
    assert [r["status"] for r in in_flight(rows)] == ["reserved", "executing"]
    assert execution_nonce([]) == 0 and execution_nonce(rows) == 6


def test_streamlit_fast_reruns_disabled() -> None:
    cfg = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert cfg["runner"]["fastReruns"] is False
    assert cfg["runner"]["magicEnabled"] is False


# ------------------------------------------------------------------ gateway (unchanged safeguards)
def test_db_guard_still_refuses_a_second_live_dispatch_while_one_is_in_flight(
        loaded: Approvals) -> None:  # noqa: F811
    ap = loaded
    server = FakeMcpServer()
    op, gw, aid = _authorized(ap, server=server)

    def still_running() -> Any:
        raise _ProcessStillRunning

    blocked = DeliveryGateway(ap.service, phase7_settings("live"), client_factory=still_running)
    with pytest.raises(_ProcessStillRunning):
        blocked.execute(op, aid, mode="live")
    assert [r["status"] for r in gw.executions(authorization_id=aid)] == ["reserved"]
    with pytest.raises(AppError) as exc:
        gw.execute(op, aid, mode="live")
    assert exc.value.codes == ["duplicate_execution_refused"]  # type: ignore[attr-defined]
    assert server.tool_calls == []  # the refused attempt never reached MCP


def test_token_refresh_failure_is_failed_not_retried_and_keeps_authorization(
        loaded: Approvals) -> None:  # noqa: F811
    ap = loaded
    server = FakeMcpServer(behaviour="token_refresh_failed")
    op, gw, aid = _authorized(ap, server=server)
    r = gw.execute(op, aid, mode="live")
    assert (r.status, r.error_code, r.delivered) == ("failed", "GOOGLE_TOKEN_REFRESH_FAILED",
                                                     False)
    assert len(server.tool_calls) == 1  # exactly one dispatch; no automatic retry
    row = _q(ap, "SELECT status, completed_at, dispatched_at FROM external_executions")[0]
    assert row["status"] == "failed" and row["completed_at"] and row["dispatched_at"]
    assert _q(ap, "SELECT status FROM approval_records WHERE approval_id = ?",
              (aid,))[0][0] == "approved"  # failure does not consume the authorization


# ------------------------------------------------------------------ Approval Center (AppTest)
def test_in_flight_execution_disables_controls_and_shows_progress(
        loaded: Approvals, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    _live_env(monkeypatch)
    ap = loaded
    op, _gw, aid = _authorized(ap)

    def still_running() -> Any:
        raise _ProcessStillRunning

    with pytest.raises(_ProcessStillRunning):
        DeliveryGateway(ap.service, phase7_settings("live"),
                        client_factory=still_running).execute(op, aid, mode="live")
    at = signin(_at("approval_center.py"))
    assert not at.exception
    assert any("Execution in progress" in i.value for i in at.info)
    assert button(at, "Execute", "google_docs_append").disabled
    assert any(b.label == "Refresh execution status" for b in at.button)
    assert "reserved" in rendered(at)  # current ledger row is shown
    button(at, "Refresh execution status").click().run()
    assert not at.exception
    assert _q(ap, "SELECT COUNT(*) FROM external_executions")[0][0] == 1


def test_token_refresh_failure_shows_guidance_and_needs_fresh_live_confirmation(
        loaded: Approvals, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    _live_env(monkeypatch)
    ap = loaded
    op, gw, aid = _authorized(ap, server=FakeMcpServer(behaviour="token_refresh_failed"))
    assert gw.execute(op, aid, mode="live").error_code == "GOOGLE_TOKEN_REFRESH_FAILED"
    at = signin(_at("approval_center.py"))
    errs = " ".join(e.value for e in at.error)
    assert "GOOGLE_TOKEN_REFRESH_FAILED" in errs and "Re-authorize" in errs
    assert "nothing was written" in errs
    assert not any("Execution in progress" in i.value for i in at.info)
    at.selectbox(key="mode:google_docs_append").set_value("live").run()
    keys = [c.key for c in at.checkbox]
    assert "live:google_docs_append:1" in keys  # nonce: a new attempt needs a new confirmation
    assert not at.checkbox(key="live:google_docs_append:1").value
    assert button(at, "Execute", "google_docs_append").disabled


def test_stale_click_from_an_earlier_render_never_starts_another_attempt(
        loaded: Approvals) -> None:  # noqa: F811
    ap = loaded  # dry_run mode: repeated dry runs are allowed by the DB, so only the UI guards
    op, gw, aid = _authorized(ap, mode="dry_run")
    at = signin(_at("approval_center.py"))
    stale = button(at, "Execute", "google_docs_append")
    assert not stale.disabled and stale.key.endswith(":0")
    gw.execute(op, aid, mode="dry_run")  # a concurrent run records an attempt meanwhile
    stale.click().run()
    assert not at.exception
    assert _q(ap, "SELECT COUNT(*) FROM external_executions")[0][0] == 1
    assert button(at, "Execute", "google_docs_append").key.endswith(":1")
    assert "dry_run_completed" in rendered(at)


def test_refusal_reruns_and_renders_the_current_ledger_not_a_stale_snapshot(
        loaded: Approvals, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    ap = loaded
    _op, _gw, _aid = _authorized(ap, mode="dry_run")
    original = DeliveryGateway.execute

    def concurrent_then_refused(self: DeliveryGateway, op: Any, aid: str, *, mode: str) -> Any:
        original(self, op, aid, mode=mode)  # the "other" script run wins the race
        raise _blocked(["duplicate_execution_refused"])

    monkeypatch.setattr(DeliveryGateway, "execute", concurrent_then_refused)
    at = signin(_at("approval_center.py"))
    assert not any(df.value.shape[0] for df in at.dataframe
                   if "execution_id" in df.value.columns and "attempt" in df.value.columns)
    button(at, "Execute", "google_docs_append").click().run()
    assert not at.exception
    errs = " ".join(e.value for e in at.error)
    assert "duplicate_execution_refused" in errs and "Nothing new was sent" in errs
    ledger = [df.value for df in at.dataframe if "attempt" in df.value.columns]
    assert ledger and "dry_run_completed" in ledger[0]["status"].tolist()
