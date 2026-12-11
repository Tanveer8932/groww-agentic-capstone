"""Phase 8: drive the demonstration walkthrough through the real Streamlit pages (AppTest).

    python eval/run_ui_walkthrough.py --demo-db <path to ui_demo_*.db> --out <new results file>

* Works on a **copy** of the demonstration database (``<runtime>/eval/ui_walkthrough_<stamp>.db``);
  the demo DB and the runtime DB are never changed.
* A temporary verifier operator (``operator:ui-verifier``) is configured only inside this process
  with a random password; its approvals exist only in the copied verification database. They are
  verification decisions, not production human approvals.
* Uses the real runtime index and embedder, real agents, reviewer, approval service and gateway.
  Investor questions are SYNTHETIC; reviews are HISTORICAL. External execution is ``dry_run``
  with synthetic destinations: no network call, nothing reaches Google Workspace.
* Refuses to overwrite an existing results file.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app" / "views"
REUSE_Q = "What documents must be provided to complete KYC?"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo-db", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.out.exists():
        print(json.dumps({"ok": False, "error": "results file exists; choose a new --out"}))
        return 2
    marker = Path(str(args.demo_db) + ".demo.json")
    if not args.demo_db.is_file() or not marker.is_file():
        print(json.dumps({"ok": False, "error": "not a prepared demonstration database"}))
        return 2

    from groww_capstone.approvals.auth import hash_password

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    work = args.demo_db.parent.parent / "eval"
    work.mkdir(parents=True, exist_ok=True)
    copy = work / f"ui_walkthrough_{stamp}.db"
    shutil.copy(args.demo_db, copy)
    shutil.copy(marker, str(copy) + ".demo.json")
    pw = secrets.token_urlsafe(18)
    os.environ.update({
        "DATABASE_URL": f"sqlite:///{copy.as_posix()}", "EXTERNAL_ACTION_MODE": "dry_run",
        "OPERATOR_ACCOUNTS": f"ui-verifier:{hash_password(pw, iterations=100_000)}",
        "GOOGLE_DOCS_DOCUMENT_ID": "DOCsynthetic" + "x" * 30,
        "GMAIL_DRAFT_RECIPIENTS": "pulse-demo@example.com"})
    for var in ("GROQ_API_KEY", "MCP_ENDPOINT", "MCP_BEARER_TOKEN"):
        os.environ.pop(var, None)

    from streamlit.testing.v1 import AppTest

    def page(name: str) -> Any:
        return AppTest.from_file(str(APP / name), default_timeout=600)

    def check(at: Any, step: str) -> None:
        if at.exception:
            raise RuntimeError(f"page exception at {step}")

    def btn(at: Any, label: str, key: str = "") -> Any:
        return next(b for b in at.button if b.label == label and key in (b.key or ""))

    def signin() -> Any:
        at = page("approval_center.py").run()
        at.text_input[0].input("ui-verifier")
        at.text_input[1].input(pw)
        btn(at, "Sign in").click().run()
        check(at, "sign-in")
        return at

    def db(sql: str) -> list[tuple[Any, ...]]:
        c = sqlite3.connect(copy)
        try:
            return [tuple(r) for r in c.execute(sql)]
        finally:
            c.close()

    r: dict[str, Any] = {
        "label": ("PHASE 8 UI WALKTHROUGH — real Streamlit pages via AppTest on a COPY of the "
                  "isolated demonstration DB; HISTORICAL reviews (not current); SYNTHETIC "
                  "questions; temporary verifier operator (not a production human approval); "
                  "dry-run delivery with synthetic destinations; genuine external operations: 0."),
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "verification_db": copy.name, "demo_marker": json.loads(marker.read_text("utf-8"))}

    # Steps 1-4: historical weekly analysis counting the five synthetic questions
    at = page("weekly_pulse.py").run()
    week = r["demo_marker"].get("week", "2026-W38")
    next(s for s in at.selectbox if s.label == "IST ISO week").set_value(week).run()
    next(c for c in at.checkbox if c.label.startswith("Include SYNTHETIC")).check().run()
    btn(at, "Run weekly analysis").click().run()
    check(at, "weekly run")
    text = " ".join(m.value for m in at.markdown)
    r["step1_4_weekly"] = {
        "metrics": {m.label: m.value for m in at.metric},
        "recurring_group_reached_5": "5/5" in text and "reached threshold" in text,
        "synthetic_warning_shown": any("SYNTHETIC" in w.value for w in at.warning),
        "blocked_explainers": [e.value for e in at.error if e.value.startswith("Blocked")],
        "explainers": db("SELECT topic_key, status, revision, origin FROM canonical_explainers")}

    # Step 5: human approval of the explainer in the Approval Center
    at = signin()
    approve = btn(at, "Approve this exact revision", "canonical_explainer")
    r["step5_explainer_approvable"] = not approve.disabled
    approve.click().run()
    check(at, "approve explainer")
    r["step5_messages"] = [s.value for s in at.success if "Approved" in s.value]

    # Steps 6-8: reuse question -> canonical reuse, zero fresh retrieval, independent review
    at = page("investor_queue.py").run()
    at.text_area[0].input(REUSE_Q)
    btn(at, "Submit question").click().run()
    btn(at, "Process this question").click().run()
    check(at, "reuse question")
    text = " ".join(m.value for m in at.markdown)
    r["step6_8_reuse"] = {
        "canonical_reuse_path_shown": "Canonical explainer reuse" in text,
        "zero_fresh_retrieval_shown": "fresh retrieval calls **0**" in text,
        "reviewer_pass_shown": "Reviewer pass" in text,
        "reuse_log": db("SELECT decision, reason_code, fresh_retrievals, reviewer_verdict FROM"
                        " canonical_reuse_log ORDER BY created_at")}

    # Steps 9-10: approve pulse; authorize Docs and Gmail separately; dry runs
    at = signin()
    btn(at, "Approve this exact revision", "weekly_pulse").click().run()
    check(at, "approve pulse")
    steps: dict[str, Any] = {}
    for action in ("google_docs_append", "gmail_create_draft"):
        other = "gmail_create_draft" if action == "google_docs_append" else "google_docs_append"
        at.checkbox(key=f"confirm:{action}").check().run()
        btn(at, "Authorize this action only", f"authorize:{action}").click().run()
        steps[action] = {"authorized": any("Authorized" in s.value for s in at.success),
                         "other_action_authorizations": len(db(
                             "SELECT 1 FROM approval_records WHERE approval_kind ="
                             f" 'action_authorization' AND action_type = '{other}'"))}
        btn(at, "Execute", f"execute:{action}").click().run()
        check(at, f"execute {action}")
        steps[action]["dry_run_message"] = any("Dry run recorded" in s.value for s in at.success)
    r["step9_10_delivery"] = steps
    r["totals"] = {
        "content_approvals": db("SELECT target_type, status, approver_id FROM approval_records"
                                " WHERE approval_kind = 'content_approval' AND status ="
                                " 'approved'"),
        "authorizations": db("SELECT action_type, status FROM approval_records WHERE"
                             " approval_kind = 'action_authorization'"),
        "executions": db("SELECT action_type, mode, status FROM external_executions"),
        "genuine_external_operations": len(db("SELECT 1 FROM external_executions WHERE mode ="
                                              " 'live'"))}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(r, indent=2, ensure_ascii=False, default=str), "utf-8")
    print(json.dumps({"ok": True, "out": str(args.out)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
