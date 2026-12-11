"""Phase 8.1 closure — MCP integration health derived from the persisted execution ledger.

"Live verified" must come only from succeeded *live* rows in ``external_executions`` (written by
``DeliveryGateway`` after a validated MCP success). Dry-run, failed and in-flight rows never count,
configuration alone never counts, and details never expose destinations or secrets. Offline only:
live behaviour uses the in-process fake MCP server.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fixtures.phase7 import Approvals, FakeMcpServer, phase7_settings
from integration.test_phase8_ui import loaded, operator_env  # noqa: F401  (pytest fixtures)

from groww_capstone.config import load_settings
from groww_capstone.models.enums import ActionType, TargetType
from groww_capstone.ui import readmodels as rm

MCP = "MCP (Google Workspace)"
DOC_ID = "DOC" + "z" * 30
TOKEN = "synthetic-token-not-real-987654"


def _settings(configured: bool = True, mode: str = "dry_run") -> Any:
    if not configured:
        return load_settings(external_action_mode=mode)
    return load_settings(mcp_endpoint="https://mcp.synthetic.invalid/", mcp_bearer_token=TOKEN,
                         external_action_mode=mode, google_docs_document_id=DOC_ID,
                         gmail_draft_recipients="someone@example.com")


def _health(settings: Any, evidence: dict[str, str] | None) -> dict[str, rm.HealthItem]:
    return {i.name: i for i in rm.integration_health(
        settings, database_ok=True, schema_version=6, index_chunks=10, index_error=None,
        operator_count=1, mcp_evidence=evidence)}


def _authorize(ap: Approvals, op: Any, action: ActionType, server: FakeMcpServer | None = None
               ) -> tuple[Any, str]:
    gw = ap.gateway_for(phase7_settings("live"), server)
    pv = gw.preview(op, ap.run_id, action)
    aid = gw.authorize(op, ap.run_id, action,
                       expected_payload_sha256=pv.payload.payload_sha256)  # type: ignore[union-attr]
    return gw, aid


# ------------------------------------------------------------------ pure state mapping
def test_configuration_alone_or_partial_evidence_is_never_live_verified(clean_env: Path) -> None:
    s = _settings(mode="live")
    for ev in (None, {}, {"google_docs_append": "2026-12-10T08:15:29Z"},
               {"gmail_create_draft": "2026-12-10T08:16:05Z", "gmail_send_email": "x"}):
        items = _health(s, ev)
        assert items[MCP].state is rm.HealthState.CONFIGURED_UNVERIFIED, ev
        assert all(i.state is not rm.HealthState.LIVE_VERIFIED for i in items.values())
    partial = _health(s, {"google_docs_append": "2026-12-10T08:15:29Z"})[MCP].detail
    assert "Gmail draft" in partial and "live Docs append succeeded" in partial


def test_full_ledger_evidence_is_live_verified_only_while_configured(clean_env: Path) -> None:
    ev = {"google_docs_append": "2026-12-10T08:15:29Z", "gmail_create_draft": "2026-12-10T08:16:05Z"}
    items = _health(_settings(), ev)
    assert items[MCP].state is rm.HealthState.LIVE_VERIFIED and items[MCP].tone == "success"
    assert "Point-in-time" in items[MCP].detail
    assert items["Groq LLM"].state is not rm.HealthState.LIVE_VERIFIED
    assert items["External execution"].state is rm.HealthState.OFFLINE_TESTED  # mode dry_run
    assert "2 of 2" in items["External execution"].detail
    unconfigured = _health(_settings(configured=False), ev)[MCP]
    assert unconfigured.state is rm.HealthState.NOT_CONFIGURED
    blob = " ".join(i.detail for i in items.values())
    assert DOC_ID not in blob and TOKEN not in blob and "someone@example.com" not in blob


# ------------------------------------------------------------------ ledger query (real DB)
def test_ledger_evidence_ignores_dry_run_and_failed_rows_and_counts_live_success(
        loaded: Approvals) -> None:  # noqa: F811
    ap = loaded
    assert rm.live_mcp_evidence(ap.storage) == {}
    op = ap.login()
    ap.approve(op, TargetType.WEEKLY_PULSE, ap.run_id)

    gw, docs_aid = _authorize(ap, op, ActionType.GOOGLE_DOCS_APPEND,
                              FakeMcpServer(behaviour="token_refresh_failed"))
    assert gw.execute(op, docs_aid, mode="dry_run").status == "dry_run_completed"
    assert gw.execute(op, docs_aid, mode="live").status == "failed"
    assert rm.live_mcp_evidence(ap.storage) == {}  # dry-run + failed never count

    ok = ap.gateway_for(phase7_settings("live"), FakeMcpServer())
    assert ok.execute(op, docs_aid, mode="live").status == "succeeded"
    ev = rm.live_mcp_evidence(ap.storage)
    assert list(ev) == ["google_docs_append"]

    gmail_gw, gmail_aid = _authorize(ap, op, ActionType.GMAIL_CREATE_DRAFT, FakeMcpServer())
    assert gmail_gw.execute(op, gmail_aid, mode="live").status == "succeeded"
    ev = rm.live_mcp_evidence(ap.storage)
    assert set(ev) == {"google_docs_append", "gmail_create_draft"}
    completed = {r[0]: r[1] for r in ap.storage.db.query(
        "SELECT action_type, completed_at FROM external_executions"
        " WHERE mode='live' AND status='succeeded'")}
    assert ev == completed  # timestamps come from the ledger, not from code


def test_evidence_query_filters_on_mode_and_status_and_known_tools() -> None:
    class _Db:
        def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[str, str]]:
            assert "mode = 'live'" in sql and "status = 'succeeded'" in sql
            return [("google_docs_append", "t1"), ("unknown_tool", "t2")]

    class _Storage:
        db = _Db()

    assert rm.live_mcp_evidence(_Storage()) == {"google_docs_append": "t1"}  # type: ignore[arg-type]
