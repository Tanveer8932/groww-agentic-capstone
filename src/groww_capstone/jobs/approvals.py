"""Human approval and external-action CLI (Phase 7). Same authenticated service as the UI.

Operator authentication: every command except ``hash-password`` and ``mcp-smoke`` signs in with
``--operator <id>`` and the password from the ``GROWW_OPERATOR_PASSWORD`` environment variable or
an interactive prompt (never a command-line argument). A server-side session is created for the
command and revoked when it ends. Operators are configured in ``OPERATOR_ACCOUNTS``.

    python -m groww_capstone.jobs.approvals hash-password            # prints a PBKDF2 hash only
    python -m groww_capstone.jobs.approvals pending --operator alice
    python -m groww_capstone.jobs.approvals revisions --operator alice --target weekly_pulse:<run_id>
    python -m groww_capstone.jobs.approvals preview --operator alice --target reply_draft:<draft_id>
    python -m groww_capstone.jobs.approvals approve --operator alice --target T:ID \
        --approval-id apr_... --revision N --sha256 <hash shown by preview>
    python -m groww_capstone.jobs.approvals reject  ... --reason inaccurate
    python -m groww_capstone.jobs.approvals edit-reply --operator alice --target reply_draft:ID \
        --revision N --body-file edited.txt
    python -m groww_capstone.jobs.approvals edit-pulse --operator alice --run-id wrun_... \
        --revision N --body-file pulse.md
    python -m groww_capstone.jobs.approvals edit-explainer --operator alice --explainer-id cex_... \
        --revision N --bullets-file bullets.txt [--title "..."]
    python -m groww_capstone.jobs.approvals history --operator alice --target T:ID
    python -m groww_capstone.jobs.approvals withdraw --operator alice --approval-id apr_... \
        --reason operator_withdrawn
    python -m groww_capstone.jobs.approvals docs-preview|gmail-preview --operator alice --run-id wrun_...
    python -m groww_capstone.jobs.approvals authorize --operator alice --run-id wrun_... \
        --action docs|gmail --payload-sha256 <hash shown by the preview>
    python -m groww_capstone.jobs.approvals execute --operator alice --authorization-id apr_... \
        --mode dry_run|live [--confirm-live]
    python -m groww_capstone.jobs.approvals ledger --operator alice [--run-id wrun_...]
    python -m groww_capstone.jobs.approvals reconcile --operator alice --execution-id exe_... \
        --outcome confirmed_written|confirmed_not_written
    python -m groww_capstone.jobs.approvals recover-stale --operator alice
    python -m groww_capstone.jobs.approvals mcp-smoke [--check-endpoint --confirm-network]

There is no command that sets a status directly, no automatic approval, and no raw SQL mutation.
Outputs never include raw destinations (masked display + fingerprints only) or credentials.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Any

from groww_capstone.approvals.auth import AuthenticatedOperator, hash_password
from groww_capstone.approvals.service import ApprovalService
from groww_capstone.approvals.validation import EditRejected, evidence_loader
from groww_capstone.config import load_settings
from groww_capstone.delivery.contract import execution_guidance
from groww_capstone.delivery.gateway import DeliveryGateway
from groww_capstone.errors import AppError
from groww_capstone.logging import configure_logging
from groww_capstone.models.enums import ActionType, TargetType
from groww_capstone.storage.factory import open_storage

ACTIONS = {"docs": ActionType.GOOGLE_DOCS_APPEND, "gmail": ActionType.GMAIL_CREATE_DRAFT}


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def _target(value: str) -> tuple[TargetType, str]:
    kind, _, tid = value.partition(":")
    return TargetType(kind), tid


def snapshot_view(s: Any) -> dict[str, Any]:
    return {"target": f"{s.target_type.value}:{s.target_id}", "label": s.label,
            "revision": s.revision, "status": s.status, "author": s.author,
            "content_sha256": s.content_sha256, "integrity_ok": s.integrity_ok,
            "synthetic": s.synthetic, "historical": s.historical,
            "reviewer_verdict": s.reviewer_verdict, "citations": s.citations,
            "findings": s.findings}


def payload_view(pv: Any) -> dict[str, Any]:
    p = pv.payload
    out: dict[str, Any] = {"mode": pv.mode, "blockers": pv.blockers,
                           "authorization": pv.authorization, "executions": pv.executions}
    if p is not None:
        out.update({
            "tool": p.tool, "destination": p.destination.display,
            "destination_fingerprint": p.destination.fingerprint,
            "pulse_revision": p.pulse_revision, "pulse_sha256": p.pulse_sha256,
            "package": [{"label": i.label, "revision": i.revision, "state": i.state,
                         "included": i.included, "content_sha256": i.content_sha256}
                        for i in p.items],
            "subject": p.subject, "exact_text": p.text, "payload_sha256": p.payload_sha256})
    return out


def _password() -> str:
    pw = os.environ.get("GROWW_OPERATOR_PASSWORD")
    return pw if pw else getpass.getpass("Operator password: ")


def run(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("hash-password")
    smoke = sub.add_parser("mcp-smoke")
    smoke.add_argument("--check-endpoint", action="store_true")
    smoke.add_argument("--confirm-network", action="store_true")

    def op_cmd(name: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name)
        p.add_argument("--operator", required=True)
        return p

    op_cmd("pending")
    for name in ("revisions", "preview", "history"):
        op_cmd(name).add_argument("--target", required=True, help="type:id")
    for name in ("approve", "reject"):
        p = op_cmd(name)
        p.add_argument("--target", required=True)
        p.add_argument("--approval-id", required=True)
        p.add_argument("--revision", type=int, required=True)
        p.add_argument("--sha256", required=True)
        if name == "reject":
            p.add_argument("--reason", required=True)
    p = op_cmd("edit-reply")
    p.add_argument("--target", required=True)
    p.add_argument("--revision", type=int, required=True)
    p.add_argument("--body-file", type=Path, required=True)
    p = op_cmd("edit-pulse")
    p.add_argument("--run-id", required=True)
    p.add_argument("--revision", type=int, required=True)
    p.add_argument("--body-file", type=Path, required=True)
    p = op_cmd("edit-explainer")
    p.add_argument("--explainer-id", required=True)
    p.add_argument("--revision", type=int, required=True)
    p.add_argument("--bullets-file", type=Path, required=True)
    p.add_argument("--title")
    p = op_cmd("withdraw")
    p.add_argument("--approval-id", required=True)
    p.add_argument("--reason", required=True)
    for name in ("docs-preview", "gmail-preview"):
        op_cmd(name).add_argument("--run-id", required=True)
    p = op_cmd("authorize")
    p.add_argument("--run-id", required=True)
    p.add_argument("--action", choices=sorted(ACTIONS), required=True)
    p.add_argument("--payload-sha256", required=True)
    p = op_cmd("execute")
    p.add_argument("--authorization-id", required=True)
    p.add_argument("--mode", choices=("dry_run", "live"), required=True)
    p.add_argument("--confirm-live", action="store_true")
    op_cmd("ledger").add_argument("--run-id")
    p = op_cmd("reconcile")
    p.add_argument("--execution-id", required=True)
    p.add_argument("--outcome", choices=("confirmed_written", "confirmed_not_written"),
                   required=True)
    op_cmd("recover-stale")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    if args.cmd == "hash-password":
        pw = getpass.getpass("New operator password (>= 12 characters): ")
        if pw != getpass.getpass("Repeat: "):
            print("Passwords do not match.", file=sys.stderr)
            return 2
        try:
            print(hash_password(pw))
        except AppError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return 0
    if args.cmd == "mcp-smoke":
        return _mcp_smoke(args)

    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        storage = open_storage(settings)
    except AppError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    svc = ApprovalService.from_settings(settings, storage, evidence=evidence_loader(settings))
    gw = DeliveryGateway(svc, settings)
    token = None
    try:
        if not svc.auth.configured:
            raise AppError("OPERATOR_ACCOUNTS is not configured; see docs/human-approval.md.")
        token = svc.auth.login(args.operator, _password())
        op = svc.auth.resolve(token)
        _dispatch(args, svc, gw, op)
        return 0
    except EditRejected as exc:
        _print({"rejected": True, "codes": exc.codes})
        return 3
    except AppError as exc:
        _print({"error": str(exc), "codes": getattr(exc, "codes", [])})
        return 2
    finally:
        if token:
            svc.auth.logout(token)
        storage.close()


def _dispatch(args: argparse.Namespace, svc: ApprovalService, gw: DeliveryGateway,
              op: AuthenticatedOperator) -> None:
    c = args.cmd
    if c == "pending":
        _print([snapshot_view(s) for s in svc.list_pending(op)])
    elif c == "revisions":
        t, tid = _target(args.target)
        svc.require_operator(op)
        _print(svc.revisions(t, tid))
    elif c == "preview":
        t, tid = _target(args.target)
        p = svc.preview(op, t, tid)
        _print({**snapshot_view(p.snapshot), "content": p.snapshot.content,
                "approval_id": p.approval_id, "request_expires_at": p.request_expires_at,
                "blockers": p.blockers, "approvable": p.approvable, "diff": p.diff})
    elif c == "history":
        t, tid = _target(args.target)
        svc.require_operator(op)
        _print({"approvals": svc.approvals_for(t, tid), "edits": svc.edits_for(t, tid),
                "revisions": [{k: r[k] for k in ("revision", "author", "content_sha256",
                                                 "created_at")} for r in svc.revisions(t, tid)]})
    elif c in ("approve", "reject"):
        t, tid = _target(args.target)
        kw = {"approval_id": args.approval_id, "expected_revision": args.revision,
              "expected_sha256": args.sha256}
        aid = (svc.approve(op, t, tid, **kw) if c == "approve"
               else svc.reject(op, t, tid, reason_code=args.reason, **kw))
        _print({"decision": c, "approval_id": aid, "approver": op.approver_id})
    elif c == "edit-reply":
        _, tid = _target(args.target)
        out = svc.edit_reply(op, tid, args.body_file.read_text(encoding="utf-8"),
                             expected_revision=args.revision)
        _print(out.__dict__ | {"target_type": out.target_type.value})
    elif c == "edit-pulse":
        out = svc.edit_pulse(op, args.run_id, args.body_file.read_text(encoding="utf-8"),
                             expected_revision=args.revision)
        _print(out.__dict__ | {"target_type": out.target_type.value})
    elif c == "edit-explainer":
        bullets = [ln for ln in args.bullets_file.read_text(encoding="utf-8").splitlines()
                   if ln.strip()]
        out = svc.edit_explainer(op, args.explainer_id, bullets, expected_revision=args.revision,
                                 title=args.title)
        _print(out.__dict__ | {"target_type": out.target_type.value})
    elif c == "withdraw":
        svc.withdraw(op, args.approval_id, args.reason)
        _print({"withdrawn": args.approval_id})
    elif c in ("docs-preview", "gmail-preview"):
        action = ACTIONS["docs" if c == "docs-preview" else "gmail"]
        _print(payload_view(gw.preview(op, args.run_id, action)))
    elif c == "authorize":
        aid = gw.authorize(op, args.run_id, ACTIONS[args.action],
                           expected_payload_sha256=args.payload_sha256)
        _print({"authorization_id": aid, "action": args.action, "approver": op.approver_id})
    elif c == "execute":
        if args.mode == "live" and not args.confirm_live:
            raise AppError("Live execution writes to Google Workspace; pass --confirm-live.")
        r = gw.execute(op, args.authorization_id, mode=args.mode)
        _print({**r.__dict__, "delivered": r.delivered,
                "note": "dry run: nothing was sent" if r.mode == "dry_run" else
                ("verified live result" if r.delivered else "not delivered"),
                "guidance": execution_guidance(r.error_code)})
    elif c == "ledger":
        svc.require_operator(op)
        _print(gw.executions(run_id=args.run_id))
    elif c == "reconcile":
        _print({"execution_id": args.execution_id,
                "status": gw.reconcile(op, args.execution_id, args.outcome)})
    elif c == "recover-stale":
        _print(gw.recover_stale(op))


def _mcp_smoke(args: argparse.Namespace) -> int:
    """Default: an OFFLINE contract smoke against an in-process fake transport (labelled mocked).
    ``--check-endpoint --confirm-network``: handshake + tools/list against the configured
    MCP_ENDPOINT only (no tools/call; nothing is written)."""
    from groww_capstone.delivery.mcp_client import McpClient

    if args.check_endpoint:
        if not args.confirm_network:
            print("--check-endpoint contacts MCP_ENDPOINT; add --confirm-network.", file=sys.stderr)
            return 2
        settings = load_settings()
        if not settings.mcp_endpoint or settings.mcp_bearer_token is None:
            _print({"healthy": False, "missing": [n for n, v in (
                ("MCP_ENDPOINT", settings.mcp_endpoint),
                ("MCP_BEARER_TOKEN", settings.mcp_bearer_token)) if not v]})
            return 2
        client = McpClient(settings.mcp_endpoint, settings.mcp_bearer_token,
                           timeout=settings.mcp_timeout_seconds,
                           connect_timeout=settings.mcp_connect_timeout_seconds,
                           handshake_retries=settings.mcp_handshake_retries)
        _print({"kind": "live handshake only (no tool call)", **client.check()})
        return 0
    from groww_capstone.delivery.smoke import offline_smoke

    _print(offline_smoke())
    return 0


def main() -> None:
    sys.exit(run())


if __name__ == "__main__":
    main()
