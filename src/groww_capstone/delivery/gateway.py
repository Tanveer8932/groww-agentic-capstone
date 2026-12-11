"""Centralized external-action gateway: authorization, execution and the execution ledger (Phase 7).

Only this module invokes MCP tools, and only for an approved, unexpired **action authorization**
that is separate per action (Google Docs append ≠ Gmail draft) and bound to: artefact, artefact
type, exact approved revision, content hash, action type, exact destination fingerprint, exact
rendered payload hash, the package manifest, approver and time. Content approval is a
prerequisite, never permission.

Execution (:meth:`DeliveryGateway.execute`) re-validates **everything** immediately before dispatch:
operator session; external-action mode; authorization state and expiry; content approval still
approved and bound to the current revision and hash; every included package item still approved;
re-rendered destination and payload hashes equal the authorized ones (a changed destination or
payload invalidates the authorization); privacy scan of the payload content. It then reserves a
unique execution row transactionally (DB trigger re-checks the binding; a partial unique index
allows at most one live execution per authorization that may have written), moves it to
``executing`` right before ``tools/call`` is sent, and persists the verified result.

* ``dry_run`` never performs network I/O and is recorded as ``dry_run_completed`` — never as a
  delivery. ``disabled`` refuses execution.
* An ambiguous result (timeout after dispatch, 5xx, malformed response) is ``outcome_unknown``:
  it is never retried automatically and blocks any replay until an operator reconciles it
  (:meth:`reconcile`) after checking the Google Doc / Gmail Drafts folder.
* The MCP server has no idempotency key (strict schemas), so the local ledger prevents duplicate
  *dispatch from this application*; it cannot make delivery exactly-once.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from groww_capstone.approvals.auth import AuthenticatedOperator
from groww_capstone.approvals.service import ApprovalService, _blocked
from groww_capstone.config import ExternalActionMode
from groww_capstone.delivery.mcp_client import McpClient, ToolCallResult, ToolOutcome
from groww_capstone.delivery.payloads import DeliveryError, DeliveryPayload, build_payload
from groww_capstone.logging import log_event
from groww_capstone.models.common import new_id
from groww_capstone.models.enums import ActionType
from groww_capstone.rag.canonical_reuse import APPROVAL_SERVICE_CHANNEL
from groww_capstone.timeutils import isoformat_utc, parse_utc, utc_now

_log = logging.getLogger(__name__)
RECONCILE_OUTCOMES = {"confirmed_written": "succeeded", "confirmed_not_written": "failed"}
#: Ledger states of an execution that has not finished yet (Phase 8.1 UI in-flight guard).
IN_FLIGHT_STATUSES = frozenset({"reserved", "executing"})


def in_flight(executions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Executions still reserved or executing — the persistent ledger is authoritative."""
    return [e for e in executions if e["status"] in IN_FLIGHT_STATUSES]


def execution_nonce(executions: list[dict[str, Any]]) -> int:
    """Ledger-derived counter used in UI widget keys: once any execution of an authorization is
    recorded, a click queued against the previous render no longer matches a widget, so a stale
    or double click can never start another attempt."""
    return len(executions)


@dataclass
class ActionPreview:
    payload: DeliveryPayload | None
    blockers: list[str]
    authorization: dict[str, Any] | None
    executions: list[dict[str, Any]] = field(default_factory=list)
    mode: str = "disabled"

    @property
    def can_authorize(self) -> bool:
        return self.payload is not None and not self.blockers


@dataclass(frozen=True)
class ExecutionResult:
    execution_id: str
    mode: str
    status: str
    error_code: str | None = None

    @property
    def delivered(self) -> bool:
        """True only for a verified *live* success (never for dry runs or mocks' labels)."""
        return self.mode == "live" and self.status == "succeeded"


class DeliveryGateway:
    def __init__(self, approvals: ApprovalService, settings: Any, *,
                 client_factory: Callable[[], McpClient] | None = None,
                 authorization_ttl: timedelta | None = None,
                 now: Callable[[], datetime] = utc_now) -> None:
        self.approvals = approvals
        self.db = approvals.db
        self.settings = settings
        self._client_factory = client_factory
        self._ttl = authorization_ttl or timedelta(hours=settings.action_authorization_ttl_hours)
        self._now = now

    @property
    def mode(self) -> ExternalActionMode:
        return ExternalActionMode(self.settings.external_action_mode)

    # ------------------------------------------------------------------ helpers
    def _content_approval(self, run_id: str, revision: int, sha: str) -> Any:
        rows = self.db.query(
            "SELECT * FROM approval_records WHERE approval_kind = 'content_approval' AND"
            " target_type = 'weekly_pulse' AND target_id = ? AND content_revision = ? AND"
            " content_sha256 = ? AND status = 'approved' AND decided_via = ?",
            (run_id, revision, sha, APPROVAL_SERVICE_CHANNEL))
        return rows[0] if rows else None

    def _active_authorization(self, run_id: str, action_type: ActionType) -> Any:
        rows = self.db.query(
            "SELECT * FROM approval_records WHERE approval_kind = 'action_authorization' AND"
            " target_type = 'weekly_pulse' AND target_id = ? AND action_type = ? AND status IN"
            " ('approved','consumed') ORDER BY created_at DESC", (run_id, action_type.value))
        return rows[0] if rows else None

    def executions(self, *, authorization_id: str | None = None, run_id: str | None = None
                   ) -> list[dict[str, Any]]:
        sql, params = "SELECT * FROM external_executions WHERE 1=1", []
        if authorization_id:
            sql += " AND authorization_id = ?"
            params.append(authorization_id)
        if run_id:
            sql += " AND target_id = ?"
            params.append(run_id)
        return [dict(r) for r in self.db.query(sql + " ORDER BY reserved_at, attempt",
                                               tuple(params))]

    # ------------------------------------------------------------------ preview
    def preview(self, op: AuthenticatedOperator, run_id: str, action_type: ActionType
                ) -> ActionPreview:
        self.approvals.require_operator(op)
        action_type = ActionType(action_type)
        blockers: list[str] = []
        payload = None
        try:
            payload = build_payload(self.db, self.settings, run_id, action_type)
        except DeliveryError as exc:
            blockers.append(_delivery_code(exc))
        if payload is not None and self._content_approval(
                run_id, payload.pulse_revision, payload.pulse_sha256) is None:
            blockers.append("content_approval_missing")
        auth = self._active_authorization(run_id, action_type)
        auth_view = None
        if auth is not None:
            stale = payload is None or (auth["payload_sha256"] != payload.payload_sha256
                                        or auth["destination_fingerprint"] !=
                                        payload.destination.fingerprint)
            expired = auth["expires_at"] is not None and parse_utc(auth["expires_at"]) <= self._now()
            auth_view = {"authorization_id": auth["approval_id"], "status": auth["status"],
                         "revision": auth["content_revision"], "approver_id": auth["approver_id"],
                         "decided_at": auth["decided_at"], "expires_at": auth["expires_at"],
                         "payload_sha256": auth["payload_sha256"],
                         "matches_current_payload": not stale, "expired": expired}
        return ActionPreview(payload, blockers, auth_view,
                             self.executions(authorization_id=auth["approval_id"]) if auth else [],
                             self.mode.value)

    # ------------------------------------------------------------------ authorization
    def authorize(self, op: AuthenticatedOperator, run_id: str, action_type: ActionType, *,
                  expected_payload_sha256: str) -> str:
        """Authorize exactly one external action for exactly the previewed payload."""
        self.approvals.require_operator(op)
        action_type = ActionType(action_type)
        if action_type not in (ActionType.GOOGLE_DOCS_APPEND, ActionType.GMAIL_CREATE_DRAFT):
            raise _blocked(["action_not_allowed"])
        try:
            payload = build_payload(self.db, self.settings, run_id, action_type)
        except DeliveryError as exc:
            raise _blocked([_delivery_code(exc)]) from None
        if payload.payload_sha256 != expected_payload_sha256:
            raise _blocked(["stale_preview"])
        content = self._content_approval(run_id, payload.pulse_revision, payload.pulse_sha256)
        if content is None:
            raise _blocked(["content_approval_missing"])
        now = self._now()
        at = isoformat_utc(now)
        aid = new_id("apr")
        try:
            with self.db.transaction() as conn:
                for r in conn.execute(
                        "SELECT approval_id, payload_sha256 FROM approval_records WHERE"
                        " approval_kind = 'action_authorization' AND action_type = ? AND"
                        " target_type = 'weekly_pulse' AND target_id = ? AND content_revision = ?"
                        " AND destination_fingerprint = ? AND status IN ('pending','approved')",
                        (action_type.value, run_id, payload.pulse_revision,
                         payload.destination.fingerprint)).fetchall():
                    if r["payload_sha256"] == payload.payload_sha256:
                        return r["approval_id"]  # already authorized for exactly this payload
                    conn.execute("UPDATE approval_records SET status = 'invalidated',"
                                 " invalidated_at = ?, invalidation_reason = 'payload_changed'"
                                 " WHERE approval_id = ?", (at, r["approval_id"]))
                conn.execute(
                    "INSERT INTO approval_records (approval_id, approval_kind, action_type,"
                    " target_type, target_id, content_revision, content_sha256,"
                    " destination_fingerprint, destination_label, content_approval_id, status,"
                    " approver_id, decided_at, created_at, payload_sha256, package_manifest_json,"
                    " expires_at, decided_via, approver_kind, decision_session_id, requested_by)"
                    " VALUES (?, 'action_authorization', ?, 'weekly_pulse', ?, ?, ?, ?, ?, ?,"
                    " 'approved', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (aid, action_type.value, run_id, payload.pulse_revision, payload.pulse_sha256,
                     payload.destination.fingerprint, payload.destination.label,
                     content["approval_id"], op.approver_id, at, at, payload.payload_sha256,
                     payload.manifest_json, isoformat_utc(now + self._ttl),
                     APPROVAL_SERVICE_CHANNEL, op.kind, op.session_id, op.approver_id))
        except sqlite3.IntegrityError:
            raise _blocked(["authorization_binding_invalid"]) from None
        log_event(_log, "delivery.authorized", authorization_id=aid, action_type=action_type.value,
                  revision=payload.pulse_revision, operator_kind=op.kind)
        return aid

    # ------------------------------------------------------------------ execution
    def _invalidate(self, authorization_id: str, reason: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("UPDATE approval_records SET status = 'invalidated', invalidated_at = ?,"
                         " invalidation_reason = ? WHERE approval_id = ? AND status = 'approved'",
                         (isoformat_utc(self._now()), reason, authorization_id))

    def _prechecks(self, auth: Any) -> DeliveryPayload:
        """Steps 1-6 of the documented gateway order; raises with safe codes."""
        if auth is None or auth["approval_kind"] != "action_authorization":
            raise _blocked(["authorization_missing"])
        if auth["status"] == "consumed":
            raise _blocked(["already_executed"])
        if auth["status"] != "approved":
            raise _blocked([f"authorization_{auth['status']}"])
        if auth["expires_at"] is None or parse_utc(auth["expires_at"]) <= self._now():
            raise _blocked(["authorization_expired"])
        if auth["decided_via"] != APPROVAL_SERVICE_CHANNEL or not auth["payload_sha256"]:
            raise _blocked(["authorization_not_from_approval_service"])
        content = self.db.query("SELECT * FROM approval_records WHERE approval_id = ?",
                                (auth["content_approval_id"],))
        if not content or content[0]["status"] != "approved":
            raise _blocked(["content_approval_not_valid"])
        action_type = ActionType(auth["action_type"])
        try:
            payload = build_payload(self.db, self.settings, auth["target_id"], action_type)
        except DeliveryError as exc:
            raise _blocked([_delivery_code(exc)]) from None
        if (payload.pulse_revision, payload.pulse_sha256) != (auth["content_revision"],
                                                              auth["content_sha256"]):
            raise _blocked(["content_revision_changed"])
        if payload.destination.fingerprint != auth["destination_fingerprint"]:
            self._invalidate(auth["approval_id"], "destination_changed")
            raise _blocked(["destination_changed"])
        if payload.manifest_json != auth["package_manifest_json"]:
            self._invalidate(auth["approval_id"], "package_changed")
            raise _blocked(["package_changed"])
        if payload.payload_sha256 != auth["payload_sha256"]:
            self._invalidate(auth["approval_id"], "payload_changed")
            raise _blocked(["payload_changed"])
        return payload

    def execute(self, op: AuthenticatedOperator, authorization_id: str, *, mode: str
                ) -> ExecutionResult:
        self.approvals.require_operator(op)
        if self.mode is ExternalActionMode.DISABLED:
            raise _blocked(["external_actions_disabled"])
        if mode not in ("dry_run", "live"):
            raise _blocked(["invalid_mode"])
        if mode == "live" and self.mode is not ExternalActionMode.LIVE:
            raise _blocked(["live_mode_not_enabled"])
        rows = self.db.query("SELECT * FROM approval_records WHERE approval_id = ?",
                             (authorization_id,))
        auth = rows[0] if rows else None
        payload = self._prechecks(auth)
        assert auth is not None
        eid = new_id("exe")
        at = isoformat_utc(self._now())
        try:
            with self.db.transaction() as conn:
                attempt = conn.execute(
                    "SELECT COALESCE(MAX(attempt), 0) + 1 FROM external_executions WHERE"
                    " authorization_id = ? AND mode = ?", (authorization_id, mode)).fetchone()[0]
                conn.execute(
                    "INSERT INTO external_executions (execution_id, authorization_id, attempt,"
                    " action_type, mcp_tool, mode, status, target_type, target_id,"
                    " content_revision, content_sha256, destination_fingerprint, payload_sha256,"
                    " operator_id, reserved_at) VALUES (?,?,?,?,?,?,'reserved',?,?,?,?,?,?,?,?)",
                    (eid, authorization_id, attempt, auth["action_type"], payload.tool, mode,
                     auth["target_type"], auth["target_id"], auth["content_revision"],
                     auth["content_sha256"], auth["destination_fingerprint"],
                     auth["payload_sha256"], op.approver_id, at))
        except sqlite3.IntegrityError as exc:
            code = ("duplicate_execution_refused" if "UNIQUE" in str(exc)
                    else "authorization_not_valid")
            raise _blocked([code]) from None
        log_event(_log, "delivery.reserved", execution_id=eid, authorization_id=authorization_id,
                  mode=mode, action_type=auth["action_type"])
        if mode == "dry_run":  # no network I/O; never a delivery
            self._finish(eid, "dry_run_completed", response_status="not_sent_dry_run")
            return ExecutionResult(eid, mode, "dry_run_completed")
        return self._dispatch(eid, payload)

    def _client(self) -> McpClient:
        if self._client_factory is not None:
            return self._client_factory()
        s = self.settings
        if not s.mcp_endpoint or s.mcp_bearer_token is None:
            raise _blocked(["mcp_not_configured"])
        return McpClient(s.mcp_endpoint, s.mcp_bearer_token, timeout=s.mcp_timeout_seconds,
                         connect_timeout=s.mcp_connect_timeout_seconds,
                         handshake_retries=s.mcp_handshake_retries)

    def _dispatch(self, eid: str, payload: DeliveryPayload) -> ExecutionResult:
        def on_dispatch() -> None:
            with self.db.transaction() as conn:
                conn.execute("UPDATE external_executions SET status = 'executing',"
                             " dispatched_at = ? WHERE execution_id = ? AND status = 'reserved'",
                             (isoformat_utc(self._now()), eid))

        try:
            client = self._client()
            result: ToolCallResult = client.call_tool(
                payload.tool, payload.arguments, on_dispatch=on_dispatch,
                expected_document_id=payload.arguments.get("documentId"))
        except Exception as exc:  # noqa: BLE001 — classified; never echoes the message
            state = self.db.query("SELECT status FROM external_executions WHERE execution_id = ?",
                                  (eid,))[0]["status"]
            status = "outcome_unknown" if state == "executing" else "failed"
            code = "client_error_after_dispatch" if state == "executing" else (
                getattr(exc, "codes", ["client_error_before_dispatch"])[0])
            self._finish(eid, status, error_code=code)
            return ExecutionResult(eid, "live", status, code)
        status = {ToolOutcome.SUCCEEDED: "succeeded", ToolOutcome.FAILED: "failed",
                  ToolOutcome.UNKNOWN: "outcome_unknown"}[result.outcome]
        self._finish(eid, status, error_code=result.error_code, response_status=result.status,
                     external_ref_sha256=result.external_ref_sha256,
                     characters_appended=result.characters_appended)
        log_event(_log, "delivery.result", execution_id=eid, status=status,
                  error_code=result.error_code or "none")
        return ExecutionResult(eid, "live", status, result.error_code)

    def _finish(self, eid: str, status: str, *, error_code: str | None = None,
                response_status: str | None = None, external_ref_sha256: str | None = None,
                characters_appended: int | None = None) -> None:
        at = isoformat_utc(self._now())
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM external_executions WHERE execution_id = ?",
                               (eid,)).fetchone()
            if status == "outcome_unknown" and row["dispatched_at"] is None:
                status = "failed"  # nothing was sent
            conn.execute(
                "UPDATE external_executions SET status = ?, completed_at = ?, error_code = ?,"
                " response_status = ?, external_ref_sha256 = ?, characters_appended = ?"
                " WHERE execution_id = ?",
                (status, at, error_code,
                 response_status, external_ref_sha256, characters_appended, eid))
            if status == "succeeded" and row["mode"] == "live":
                conn.execute("UPDATE approval_records SET status = 'consumed' WHERE"
                             " approval_id = ? AND status = 'approved'",
                             (row["authorization_id"],))

    # ------------------------------------------------------------------ recovery
    def reconcile(self, op: AuthenticatedOperator, execution_id: str, outcome: str) -> str:
        """Resolve an ``outcome_unknown`` execution after the operator checked the destination."""
        self.approvals.require_operator(op)
        if outcome not in RECONCILE_OUTCOMES:
            raise _blocked(["invalid_reconciliation"])
        status = RECONCILE_OUTCOMES[outcome]
        at = isoformat_utc(self._now())
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM external_executions WHERE execution_id = ?",
                               (execution_id,)).fetchone()
            if row is None or row["status"] != "outcome_unknown":
                raise _blocked(["execution_not_unknown"])
            conn.execute("UPDATE external_executions SET status = ?, reconciled_by = ?,"
                         " reconciled_at = ?, reconciliation_code = ? WHERE execution_id = ?",
                         (status, op.approver_id, at, outcome, execution_id))
            if status == "succeeded":
                conn.execute("UPDATE approval_records SET status = 'consumed' WHERE"
                             " approval_id = ? AND status = 'approved'",
                             (row["authorization_id"],))
        log_event(_log, "delivery.reconciled", execution_id=execution_id, status=status,
                  operator_kind=op.kind)
        return status

    def recover_stale(self, op: AuthenticatedOperator, *, older_than: timedelta =
                      timedelta(minutes=15)) -> dict[str, int]:
        """Executions left by a crashed process: ``reserved`` (never sent) → failed;
        ``executing`` (may have been sent) → outcome_unknown (needs reconciliation)."""
        self.approvals.require_operator(op)
        cutoff = isoformat_utc(self._now() - older_than)
        at = isoformat_utc(self._now())
        with self.db.transaction() as conn:
            a = conn.execute("UPDATE external_executions SET status = 'failed', completed_at = ?,"
                             " error_code = 'abandoned_before_dispatch' WHERE status = 'reserved'"
                             " AND reserved_at < ?", (at, cutoff)).rowcount
            b = conn.execute("UPDATE external_executions SET status = 'outcome_unknown',"
                             " completed_at = ?, error_code = 'abandoned_after_dispatch' WHERE"
                             " status = 'executing' AND dispatched_at < ?", (at, cutoff)).rowcount
        return {"reserved_to_failed": a, "executing_to_outcome_unknown": b}


def _delivery_code(exc: Exception) -> str:
    msg = str(exc).lower()
    if "google_docs_document_id" in msg:
        return "docs_destination_not_configured_or_invalid"
    if "gmail_draft_recipients" in msg:
        return "gmail_destination_not_configured_or_invalid"
    if "privacy" in msg:
        return "payload_privacy_check_failed"
    if "content approval" in msg:
        return "content_approval_missing"
    if "no pulse" in msg:
        return "pulse_missing"
    return "delivery_unavailable"


__all__ = ["IN_FLIGHT_STATUSES", "ActionPreview", "DeliveryGateway", "ExecutionResult",
           "execution_nonce", "in_flight"]
