"""Phase 7: separate external-action authorization, execution gateway, ledger and idempotency.

Every "live" execution here goes to a FAKE MCP server (mocked delivery) — never Google Workspace.
Approvals are TEST approvals by authenticated test operators in a temporary database."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from fixtures.phase7 import (
    DOC_ID,
    RECIPIENT,
    Approvals,
    FakeMcpServer,
    build_approvals,
    phase7_settings,
)

from groww_capstone.approvals.service import ApprovalService
from groww_capstone.delivery.gateway import DeliveryGateway
from groww_capstone.errors import ApprovalError
from groww_capstone.models.enums import ActionType, TargetType
from groww_capstone.storage.db import Database
from groww_capstone.storage.repositories import Storage

DOCS, GMAIL = ActionType.GOOGLE_DOCS_APPEND, ActionType.GMAIL_CREATE_DRAFT


@pytest.fixture
def ap(tmp_path: Path, storage: Storage, clean_env: Path) -> Approvals:
    a = build_approvals(tmp_path, storage)
    op = a.login()
    a.approve(op, TargetType.WEEKLY_PULSE, a.run_id)
    return a


def _codes(exc: pytest.ExceptionInfo[BaseException]) -> list[str]:
    return getattr(exc.value, "codes", [])


def _authorize(ap: Approvals, action: ActionType, gw: DeliveryGateway | None = None) -> str:
    gw = gw or ap.gateway
    op = ap.login()
    pv = gw.preview(op, ap.run_id, action)
    assert pv.can_authorize, pv.blockers
    return gw.authorize(op, ap.run_id, action, expected_payload_sha256=pv.payload.payload_sha256)


# ------------------------------------------------------------------ previews
def test_docs_and_gmail_previews_show_exact_payload_and_masked_destination(ap: Approvals) -> None:
    op = ap.login()
    d = ap.gateway.preview(op, ap.run_id, DOCS)
    g = ap.gateway.preview(op, ap.run_id, GMAIL)
    assert d.payload.tool == "google_docs_append_content" and g.payload.tool == "gmail_create_draft"
    assert d.payload.arguments["content"] == d.payload.text
    assert g.payload.arguments["body"] == g.payload.text and g.payload.subject.startswith("[Draft]")
    assert DOC_ID not in d.payload.destination.display and RECIPIENT not in (
        g.payload.destination.display)
    assert d.authorization is None and g.authorization is None and d.mode == "live"
    assert "approved revision r1" in d.payload.text
    # the explainer is pending, so it is listed as NOT included — never silently delivered
    assert "Canonical explainers not included" in d.payload.text
    assert [i.included for i in d.payload.items] == [True, False]


def test_authorization_requires_content_approval(tmp_path: Path, storage: Storage,
                                                 clean_env: Path) -> None:
    a = build_approvals(tmp_path, storage)
    op = a.login()
    pv = a.gateway.preview(op, a.run_id, DOCS)
    assert pv.payload is None and "content_approval_missing" in pv.blockers
    with pytest.raises(ApprovalError) as exc:
        a.gateway.authorize(op, a.run_id, DOCS, expected_payload_sha256="0" * 64)
    assert _codes(exc) == ["content_approval_missing"]


def test_content_approval_alone_executes_nothing(ap: Approvals) -> None:
    assert ap.server.requests == []
    assert ap.storage.db.query("SELECT COUNT(*) FROM approval_records WHERE approval_kind ="
                               " 'action_authorization'")[0][0] == 0


# ------------------------------------------------------------------ separate authorizations
def test_docs_and_gmail_are_authorized_and_executed_independently(ap: Approvals) -> None:
    op = ap.login()
    docs_id = _authorize(ap, DOCS)
    rec = ap.storage.db.query("SELECT * FROM approval_records WHERE approval_id = ?",
                              (docs_id,))[0]
    pv = ap.gateway.preview(op, ap.run_id, DOCS)
    assert rec["action_type"] == "google_docs_append" and rec["payload_sha256"] == (
        pv.payload.payload_sha256)
    assert rec["destination_fingerprint"] == pv.payload.destination.fingerprint
    assert rec["content_revision"] == 1 and rec["expires_at"] and rec["package_manifest_json"]
    assert DOC_ID not in str(dict(rec))  # only fingerprints are persisted
    assert ap.gateway.preview(op, ap.run_id, GMAIL).authorization is None  # Gmail unauthorized
    assert ap.server.requests == []  # authorizing executes nothing
    r = ap.gateway.execute(op, docs_id, mode="live")
    assert r.status == "succeeded" and r.delivered
    calls = ap.server.tool_calls
    assert [c["params"]["name"] for c in calls] == ["google_docs_append_content"]
    assert calls[0]["params"]["arguments"] == pv.payload.arguments  # exact preview == payload
    with pytest.raises(ApprovalError):  # a Docs authorization never authorizes Gmail
        ap.gateway.execute(op, "apr_notagmailauthorization", mode="live")
    gmail_id = _authorize(ap, GMAIL)
    assert gmail_id != docs_id
    assert ap.gateway.execute(op, gmail_id, mode="live").status == "succeeded"
    names = [c["params"]["name"] for c in ap.server.tool_calls]
    assert names == ["google_docs_append_content", "gmail_create_draft"]
    assert "gmail_send_email" not in names


def test_reauthorizing_same_payload_is_idempotent(ap: Approvals) -> None:
    assert _authorize(ap, DOCS) == _authorize(ap, DOCS)


def test_stale_payload_preview_is_refused(ap: Approvals) -> None:
    with pytest.raises(ApprovalError) as exc:
        ap.gateway.authorize(ap.login(), ap.run_id, DOCS, expected_payload_sha256="0" * 64)
    assert _codes(exc) == ["stale_preview"]


def test_package_change_invalidates_authorization(ap: Approvals) -> None:
    op = ap.login()
    docs_id = _authorize(ap, DOCS)
    ap.approve(op, TargetType.CANONICAL_EXPLAINER, ap.explainer_id)  # package now includes it
    with pytest.raises(ApprovalError) as exc:
        ap.gateway.execute(op, docs_id, mode="live")
    assert _codes(exc) == ["package_changed"]
    assert ap.server.tool_calls == []
    new_id = _authorize(ap, DOCS)
    manifest = ap.storage.db.query("SELECT package_manifest_json FROM approval_records WHERE"
                                   " approval_id = ?", (new_id,))[0][0]
    assert ap.explainer_id in manifest and ap.run_id in manifest


def test_destination_change_invalidates_authorization(ap: Approvals) -> None:
    gmail_id = _authorize(ap, GMAIL)
    gw = ap.gateway_for(phase7_settings(gmail_draft_recipients="someone-else@example.com"))
    with pytest.raises(ApprovalError) as exc:
        gw.execute(ap.login(), gmail_id, mode="live")
    assert _codes(exc) == ["destination_changed"]
    assert ap.storage.db.query("SELECT status, invalidation_reason FROM approval_records WHERE"
                               " approval_id = ?", (gmail_id,))[0][:] == ("invalidated",
                                                                          "destination_changed")
    assert ap.server.tool_calls == []


def test_withdrawn_content_approval_invalidates_authorizations(ap: Approvals) -> None:
    op = ap.login()
    docs_id = _authorize(ap, DOCS)
    content = ap.storage.db.query("SELECT content_approval_id FROM approval_records WHERE"
                                  " approval_id = ?", (docs_id,))[0][0]
    ap.service.withdraw(op, content, "content_concern")
    with pytest.raises(ApprovalError) as exc:
        ap.gateway.execute(op, docs_id, mode="live")
    assert _codes(exc) == ["authorization_invalidated"]
    assert ap.server.tool_calls == []


def test_tampered_content_or_expired_authorization_is_refused(ap: Approvals) -> None:
    op = ap.login()
    docs_id = _authorize(ap, DOCS)
    db = ap.storage.db
    db.execute("DROP TRIGGER trg_approval_binding_v6_immutable")
    db.execute("UPDATE approval_records SET expires_at = '2020-01-01T00:00:00Z' WHERE"
               " approval_id = ?", (docs_id,))
    with pytest.raises(ApprovalError) as exc:
        ap.gateway.execute(op, docs_id, mode="live")
    assert _codes(exc) == ["authorization_expired"]
    gmail_id = _authorize(ap, GMAIL)
    db.execute("DROP TRIGGER trg_weekly_pulse_content_immutable")
    db.execute("UPDATE weekly_pulses SET body_markdown = body_markdown || 'tampered' WHERE"
               " run_id = ?", (ap.run_id,))
    with pytest.raises(ApprovalError):
        ap.gateway.execute(op, gmail_id, mode="live")
    assert ap.server.tool_calls == []


def test_db_refuses_reservation_with_wrong_payload_or_destination(ap: Approvals) -> None:
    docs_id = _authorize(ap, DOCS)
    rec = ap.storage.db.query("SELECT * FROM approval_records WHERE approval_id = ?",
                              (docs_id,))[0]
    base = ["exe_manualreservation", docs_id, 1, "google_docs_append",
            "google_docs_append_content", "live", "reserved", "weekly_pulse", ap.run_id,
            rec["content_revision"], rec["content_sha256"], rec["destination_fingerprint"],
            rec["payload_sha256"], "operator:x", "2026-12-07T00:00:00Z"]
    sql = ("INSERT INTO external_executions (execution_id, authorization_id, attempt, action_type,"
           " mcp_tool, mode, status, target_type, target_id, content_revision, content_sha256,"
           " destination_fingerprint, payload_sha256, operator_id, reserved_at)"
           " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
    for idx, value in ((12, "f" * 64), (11, "e" * 64), (10, "d" * 64), (9, 2),
                       (3, "gmail_create_draft")):
        bad = list(base)
        bad[idx] = value
        if idx == 3:
            bad[4] = "gmail_create_draft"
        with pytest.raises(sqlite3.IntegrityError):
            ap.storage.db.execute(sql, tuple(bad))


# ------------------------------------------------------------------ modes
def test_dry_run_never_sends_and_is_not_delivery(ap: Approvals) -> None:
    op = ap.login()
    docs_id = _authorize(ap, DOCS)
    gw = ap.gateway_for(phase7_settings("dry_run"))
    r = gw.execute(op, docs_id, mode="dry_run")
    assert r.status == "dry_run_completed" and not r.delivered
    assert ap.server.requests == []  # no network I/O at all
    assert ap.storage.db.query("SELECT status FROM approval_records WHERE approval_id = ?",
                               (docs_id,))[0][0] == "approved"  # not consumed
    with pytest.raises(ApprovalError) as exc:
        gw.execute(op, docs_id, mode="live")
    assert _codes(exc) == ["live_mode_not_enabled"]
    row = ap.storage.db.query("SELECT * FROM external_executions")[0]
    assert (row["mode"], row["status"], row["response_status"]) == (
        "dry_run", "dry_run_completed", "not_sent_dry_run")


def test_disabled_mode_refuses_execution(ap: Approvals) -> None:
    docs_id = _authorize(ap, DOCS)
    gw = ap.gateway_for(phase7_settings("disabled"))
    for mode in ("dry_run", "live"):
        with pytest.raises(ApprovalError) as exc:
            gw.execute(ap.login(), docs_id, mode=mode)
        assert _codes(exc) == ["external_actions_disabled"]
    assert ap.server.requests == []


# ------------------------------------------------------------------ idempotency / concurrency
def test_duplicate_execution_is_prevented(ap: Approvals) -> None:
    op = ap.login()
    docs_id = _authorize(ap, DOCS)
    assert ap.gateway.execute(op, docs_id, mode="live").status == "succeeded"
    with pytest.raises(ApprovalError) as exc:
        ap.gateway.execute(op, docs_id, mode="live")
    assert _codes(exc) == ["already_executed"]
    assert len(ap.server.tool_calls) == 1


def test_concurrent_execution_dispatches_once(ap: Approvals, tmp_path: Path) -> None:
    docs_id = _authorize(ap, DOCS)
    server = FakeMcpServer()
    barrier = threading.Barrier(2)
    results: list[object] = []

    def worker() -> None:
        db = Database(Path(str(ap.storage.db.path)))
        st = Storage(db)
        svc = ApprovalService(st, type(ap.auth).for_tests(db, {"alice": "alice-test-password-1"}),
                              evidence=ap.service._evidence, allow_test_operators=True)
        gw = DeliveryGateway(svc, ap.settings, client_factory=lambda: server.client())
        op = svc.auth.resolve(svc.auth.login("alice", "alice-test-password-1"))
        barrier.wait()
        try:
            results.append(gw.execute(op, docs_id, mode="live").status)
        except ApprovalError as exc:
            results.append(exc.codes)  # type: ignore[attr-defined]
        finally:
            db.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("succeeded") == 1, results
    assert len(server.tool_calls) == 1


# ------------------------------------------------------------------ failures and unknown outcomes
def test_network_failure_is_definite_and_allows_explicit_new_attempt(ap: Approvals) -> None:
    op = ap.login()
    docs_id = _authorize(ap, DOCS)
    bad = FakeMcpServer(behaviour="connect_fail_on_call")
    r = ap.gateway_for(ap.settings, bad).execute(op, docs_id, mode="live")
    assert (r.status, r.error_code) == ("failed", "connect_failed")
    r2 = ap.gateway.execute(op, docs_id, mode="live")  # explicit operator retry, attempt 2
    assert r2.status == "succeeded"
    attempts = [x["attempt"] for x in ap.gateway.executions(authorization_id=docs_id)]
    assert attempts == [1, 2]


def test_handshake_timeout_before_dispatch_never_calls_tool(ap: Approvals) -> None:
    docs_id = _authorize(ap, DOCS)
    srv = FakeMcpServer(handshake_failures=10)
    r = ap.gateway_for(ap.settings, srv).execute(ap.login(), docs_id, mode="live")
    assert r.status == "failed" and srv.tool_calls == []
    row = ap.gateway.executions(authorization_id=docs_id)[0]
    assert row["dispatched_at"] is None


def test_auth_failure_is_safe(ap: Approvals) -> None:
    docs_id = _authorize(ap, DOCS)
    srv = FakeMcpServer()
    gw = DeliveryGateway(ap.service, ap.settings,
                         client_factory=lambda: srv.client(token="wrong-client-token-xxxxxxxxx"))
    r = gw.execute(ap.login(), docs_id, mode="live")
    assert srv.tool_calls == []
    assert (r.status, r.error_code) == ("failed", "mcp_auth_rejected")


@pytest.mark.parametrize("behaviour", ["timeout_after_dispatch", "invalid_response",
                                       "server_500"])
def test_ambiguous_outcome_blocks_replay_until_reconciled(ap: Approvals, behaviour: str) -> None:
    op = ap.login()
    docs_id = _authorize(ap, DOCS)
    srv = FakeMcpServer(behaviour=behaviour)
    gw = ap.gateway_for(ap.settings, srv)
    r = gw.execute(op, docs_id, mode="live")
    assert r.status == "outcome_unknown" and not r.delivered
    with pytest.raises(ApprovalError) as exc:  # no blind replay
        ap.gateway.execute(op, docs_id, mode="live")
    assert _codes(exc) == ["duplicate_execution_refused"]
    assert len(srv.tool_calls) == 1 and ap.server.tool_calls == []
    with pytest.raises(ApprovalError):
        ap.gateway.reconcile(op, r.execution_id, "maybe")
    assert ap.gateway.reconcile(op, r.execution_id, "confirmed_not_written") == "failed"
    assert ap.gateway.execute(op, docs_id, mode="live").status == "succeeded"


def test_reconcile_written_consumes_authorization(ap: Approvals) -> None:
    op = ap.login()
    docs_id = _authorize(ap, DOCS)
    r = ap.gateway_for(ap.settings, FakeMcpServer(behaviour="timeout_after_dispatch")).execute(
        op, docs_id, mode="live")
    assert ap.gateway.reconcile(op, r.execution_id, "confirmed_written") == "succeeded"
    row = ap.gateway.executions(authorization_id=docs_id)[0]
    assert row["reconciled_by"] == "test-operator:alice"
    with pytest.raises(ApprovalError) as exc:
        ap.gateway.execute(op, docs_id, mode="live")
    assert _codes(exc) == ["already_executed"]


def test_server_tool_error_is_definite_failure(ap: Approvals) -> None:
    docs_id = _authorize(ap, DOCS)
    r = ap.gateway_for(ap.settings, FakeMcpServer(behaviour="google_auth")).execute(
        ap.login(), docs_id, mode="live")
    assert (r.status, r.error_code) == ("failed", "GOOGLE_AUTH_REQUIRED")


def test_recover_stale_executions(ap: Approvals) -> None:
    docs_id = _authorize(ap, DOCS)
    rec = ap.storage.db.query("SELECT * FROM approval_records WHERE approval_id = ?",
                              (docs_id,))[0]
    ap.storage.db.execute(
        "INSERT INTO external_executions (execution_id, authorization_id, attempt, action_type,"
        " mcp_tool, mode, status, target_type, target_id, content_revision, content_sha256,"
        " destination_fingerprint, payload_sha256, operator_id, reserved_at) VALUES"
        " ('exe_crashedprocessrow', ?, 1, 'google_docs_append', 'google_docs_append_content',"
        " 'live', 'reserved', 'weekly_pulse', ?, ?, ?, ?, ?, 'operator:x', ?)",
        (docs_id, ap.run_id, rec["content_revision"], rec["content_sha256"],
         rec["destination_fingerprint"], rec["payload_sha256"], rec["created_at"]))
    ap.storage.db.execute("UPDATE external_executions SET status = 'executing', dispatched_at ="
                          " '2020-01-01T00:00:00Z'")
    out = ap.gateway.recover_stale(ap.login())
    assert out == {"reserved_to_failed": 0, "executing_to_outcome_unknown": 1}


def test_execution_ledger_is_immutable(ap: Approvals) -> None:
    docs_id = _authorize(ap, DOCS)
    ap.gateway.execute(ap.login(), docs_id, mode="live")
    db = ap.storage.db
    for sql in ("UPDATE external_executions SET status = 'failed'",
                "UPDATE external_executions SET payload_sha256 = ?",
                "DELETE FROM external_executions"):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql, ("0" * 64,) if "?" in sql else ())


# ------------------------------------------------------------------ privacy before dispatch
def test_pii_in_payload_is_rejected_before_dispatch(ap: Approvals,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    import groww_capstone.delivery.payloads as payloads

    docs_id = _authorize(ap, DOCS)
    real = payloads.render_package_text

    def leaky(db, run_id):  # type: ignore[no-untyped-def]
        pulse, items, text = real(db, run_id)
        return pulse, items, text + "Call me on 98765 43210 for details.\n"

    monkeypatch.setattr(payloads, "render_package_text", leaky)
    with pytest.raises(ApprovalError) as exc:
        ap.gateway.execute(ap.login(), docs_id, mode="live")
    assert _codes(exc) == ["payload_privacy_check_failed"]
    assert ap.server.requests == []
    assert "98765" not in str(exc.value)


def test_no_email_sending_capability_exists() -> None:
    from groww_capstone.delivery.contract import ALLOWED_TOOLS

    assert "gmail_send_email" not in ALLOWED_TOOLS
    assert not any("send" in a.value for a in ActionType)
