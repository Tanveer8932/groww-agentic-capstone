"""Approval Center — authenticated content decisions, separate Docs / Gmail authorization, and the
execution ledger (Phase 7 services; Phase 8 layout).

Security boundaries (unchanged from Phase 7):

* Operators sign in against ``OPERATOR_ACCOUNTS`` (PBKDF2). The browser session keeps only an
  opaque token; **every** action re-resolves it against the server-side ``operator_sessions`` table,
  so Streamlit session state alone never authorizes anything.
* Content decisions go only through ``ApprovalService`` with the exact revision and SHA-256 shown.
  Edits create a new revision, are re-validated, and need a new approval.
* External actions go only through ``DeliveryGateway``: one authorization per action (Docs ≠ Gmail),
  bound to the exact payload hash; execution is a separate control; Gmail is draft-only;
  ``outcome_unknown`` requires reconciliation and has no retry control.
* The exact destination is masked by default. An authenticated operator may reveal it for
  verification; the revealed value is rendered for that view only and is never logged or stored.
"""

from __future__ import annotations

from typing import Any

import streamlit as st

from groww_capstone.approvals.service import REJECTION_REASONS, ApprovalService
from groww_capstone.approvals.validation import EditRejected
from groww_capstone.delivery.contract import execution_guidance
from groww_capstone.delivery.gateway import DeliveryGateway, execution_nonce, in_flight
from groww_capstone.errors import AppError
from groww_capstone.models.enums import ActionType, TargetType
from groww_capstone.ui import components as ui
from groww_capstone.ui import readmodels as rm
from groww_capstone.ui.runtime import evidence, settings_or_stop, storage_or_stop

ui.page_header("Approval Center", "Human decisions on investor replies, weekly pulses and "
               "canonical explainers, then separate authorization and execution of each external "
               "action. Nothing is approved or sent automatically.")

settings = settings_or_stop()
storage = storage_or_stop(settings)
try:
    svc = ApprovalService.from_settings(settings, storage, evidence=evidence(settings))
except AppError as exc:
    ui.safe_error(exc, "Operator configuration is invalid.")
    st.stop()
gw = DeliveryGateway(svc, settings)

if not svc.auth.configured:
    st.error("No operator accounts are configured. Set OPERATOR_ACCOUNTS (see "
             "docs/human-approval.md and docs/live-integration-setup.md); approvals are "
             "unavailable until then.")
    st.stop()

# ------------------------------------------------------------------ authentication
op = None
token = st.session_state.get("operator_token")
if token:
    try:
        op = svc.auth.resolve(token)
    except AppError:
        st.session_state.pop("operator_token", None)
        st.warning("Your operator session has expired. Sign in again.")
if op is None:
    with st.container(border=True):
        st.subheader("Operator sign-in")
        with st.form("login"):
            who = st.text_input("Operator ID")
            pw = st.text_input("Password", type="password")
            if st.form_submit_button("Sign in", type="primary"):
                try:
                    st.session_state["operator_token"] = svc.auth.login(who, pw)
                    st.rerun()
                except AppError as exc:
                    st.error(exc.public_message)
    st.stop()

top_a, top_b = st.columns([5, 1], vertical_alignment="center")
top_a.success(f"Signed in as **{op.approver_id}** · session expires {op.expires_at:%H:%M} UTC")
if top_b.button("Sign out"):
    svc.auth.logout(st.session_state.pop("operator_token", None))
    st.rerun()
st.caption(f"External action mode: **{settings.external_action_mode.value}**. Content approval "
           "never executes an external action; Docs and Gmail each need their own "
           "authorization and a separate execution step.")

if notice := st.session_state.pop("ac_notice", None):
    kind, msg, diff = notice
    getattr(st, kind)(msg)
    if diff:
        st.code(diff, language="diff")


def _fail(exc: Exception) -> None:
    if isinstance(exc, EditRejected):
        st.error("Edit rejected by revalidation: " + ", ".join(exc.codes))
    else:
        ui.safe_error(exc)


def _notice(kind: str, msg: str, diff: str | None = None) -> None:
    st.session_state["ac_notice"] = (kind, msg, diff)
    st.rerun()


EDIT_RULES = {
    TargetType.REPLY_DRAFT: (
        "Editable: the reply body. The citation and last-updated footer are fixed. A factual "
        "reply must stay extractively grounded in the cited official source (≤ 3 sentences, no "
        "advice); every edit is re-reviewed before it can be approved."),
    TargetType.WEEKLY_PULSE: (
        "Editable: the wording of the three action ideas only. Themes, counts and the three "
        "verified quotes are fixed because they must remain verbatim and traceable to stored "
        "reviews; the 250-word limit is re-checked."),
    TargetType.CANONICAL_EXPLAINER: (
        "Editable: the title and the selection of bullets. Each bullet must remain verbatim "
        "from the two original official sources (claim evidence is re-checked), so facts "
        "cannot be rewritten freely."),
}


def decision_panel(snap: Any) -> None:
    key = f"{snap.target_type.value}:{snap.target_id}"
    try:
        p = svc.preview(op, snap.target_type, snap.target_id)
    except AppError as exc:
        _fail(exc)
        return
    s = p.snapshot
    a, b = st.columns([4, 2], vertical_alignment="center")
    a.markdown(f"**{ui.md_escape(s.label)}**")
    with b:
        ui.status_badge(s.status)
    if s.synthetic:
        ui.data_label("synthetic")
    if s.historical:
        ui.data_label("historical")
    st.caption(f"Artifact `{key}` · revision **{s.revision}** · author {s.author} · integrity "
               f"{'verified' if s.integrity_ok else 'FAILED'}")
    st.caption(f"Content SHA-256 `{s.content_sha256}`")
    st.markdown("**Exact content under review**")
    ui.plain_block(s.content)
    if s.citations:
        st.markdown("**Official citations**")
        for c in s.citations:
            ui.citation(c.get("title"), c.get("url"), revision=c.get("revision"),
                        last_checked=c.get("last_checked") or c.get("last_updated"))
    st.markdown(f"**Independent reviewer:** {ui.status_text(s.reviewer_verdict or 'n/a')}")
    ui.findings_table(s.findings)
    if p.blockers:
        st.warning("Approval blocked: " + ", ".join(p.blockers))
    if p.diff:
        st.markdown("**Change from the previous revision**")
        st.code(p.diff, language="diff")
    c1, c2 = st.columns(2)
    if c1.button("Approve this exact revision", key=f"approve:{key}", type="primary",
                 disabled=not p.approvable):
        try:
            svc.approve(op, s.target_type, s.target_id, approval_id=p.approval_id,
                        expected_revision=s.revision, expected_sha256=s.content_sha256)
            _notice("success", f"Approved revision {s.revision} of {key}.")
        except AppError as exc:
            _fail(exc)
    reason = c2.selectbox("Rejection reason", sorted(REJECTION_REASONS), key=f"reason:{key}")
    if c2.button("Reject", key=f"reject:{key}"):
        try:
            svc.reject(op, s.target_type, s.target_id, approval_id=p.approval_id,
                       expected_revision=s.revision, expected_sha256=s.content_sha256,
                       reason_code=reason)
            _notice("success", f"Rejected revision {s.revision} of {key} ({reason}).")
        except AppError as exc:
            _fail(exc)
    with st.expander("Edit (creates a new revision; needs a new approval)"):
        st.caption(EDIT_RULES[s.target_type])
        with st.form(f"edit:{key}"):
            title = None
            if s.target_type is TargetType.REPLY_DRAFT:
                new = st.text_area("Reply body", s.meta["body"], key=f"body:{key}")
            elif s.target_type is TargetType.WEEKLY_PULSE:
                new = st.text_area("Pulse (only action-idea wording is editable)", s.content,
                                   height=380, key=f"body:{key}")
            else:
                title = st.text_input("Title", s.meta["title"] or "", key=f"title:{key}")
                new = st.text_area("Bullets (one per line; verbatim from the two official "
                                   "sources)", "\n".join(s.meta["bullets"]), key=f"body:{key}")
            if st.form_submit_button("Submit edit"):
                try:
                    if s.target_type is TargetType.REPLY_DRAFT:
                        out = svc.edit_reply(op, s.target_id, new, expected_revision=s.revision)
                    elif s.target_type is TargetType.WEEKLY_PULSE:
                        out = svc.edit_pulse(op, s.target_id, new, expected_revision=s.revision)
                    else:
                        out = svc.edit_explainer(
                            op, s.target_id, [x for x in new.splitlines() if x.strip()],
                            expected_revision=s.revision, title=title)
                    _notice("success",
                            f"Revalidation passed. Revision {out.to_revision} created (SHA-256 "
                            f"{out.after_sha256[:16]}…); {out.invalidated_approvals} earlier "
                            "approval(s) invalidated. The new revision now needs approval.",
                            out.diff)
                except (AppError, EditRejected) as exc:
                    _fail(exc)


def pending_tab(target: TargetType, empty: str) -> None:
    try:
        items = [x for x in svc.list_pending(op) if x.target_type is target]
    except AppError as exc:
        _fail(exc)
        return
    if not items:
        ui.empty_state(empty)
        return
    st.caption(f"{len(items)} item(s) awaiting a decision.")
    by_id = {x.target_id: x for x in items}  # stable options: decisions shrink the list
    if st.session_state.get(f"pick:{target.value}") not in by_id:
        st.session_state.pop(f"pick:{target.value}", None)  # decided item left the list
    pick = st.selectbox("Select item", list(by_id),
                        format_func=lambda i: f"{by_id[i].label} · r{by_id[i].revision}",
                        key=f"pick:{target.value}")
    with st.container(border=True):
        decision_panel(by_id[pick] if pick in by_id else items[0])


RUNS_SQL = ("SELECT p.run_id, r.iso_week, r.mode, p.revision, p.status FROM weekly_pulses p JOIN"
            " weekly_runs r ON r.run_id = p.run_id WHERE p.revision = (SELECT MAX(revision) FROM"
            " weekly_pulses x WHERE x.run_id = p.run_id) ORDER BY p.created_at DESC")


def delivery_tab(action: ActionType) -> None:
    runs = storage.db.query(RUNS_SQL)
    if not runs:
        ui.empty_state("No weekly pulse exists yet.")
        return
    choice = st.selectbox("Weekly run", [r["run_id"] for r in runs], key=f"run:{action.value}",
                          format_func=lambda rid: next(
                              f"{r['iso_week']} · {r['mode']} · pulse r{r['revision']} · "
                              f"{ui.status_text(r['status'])}" for r in runs
                              if r["run_id"] == rid))
    try:
        pv = gw.preview(op, choice, action)
    except AppError as exc:
        _fail(exc)
        return
    if pv.blockers:
        st.warning("Not available: " + ", ".join(pv.blockers))
    pl = pv.payload
    if pl is not None:
        with st.container(border=True):
            st.markdown("**Intended destination**")
            st.markdown(f"{ui.md_escape(pl.destination.display)} · fingerprint "
                        f"`{ui.sha_short(pl.destination.fingerprint)}`")
            if st.toggle("Reveal exact destination for verification", key=f"reveal:{action.value}",
                         help="Shown only to you, for this view; never logged or stored."):
                try:
                    svc.require_operator(op)  # re-check the server-side session
                    st.code("\n".join(f"{k}: {v if isinstance(v, str) else ', '.join(v)}"
                                      for k, v in pl.destination.arguments.items()),
                            language=None)
                except AppError as exc:
                    _fail(exc)
            st.caption(f"Pulse revision r{pl.pulse_revision} · content SHA-256 "
                       f"`{pl.pulse_sha256}`")
            st.caption(f"Payload SHA-256 `{pl.payload_sha256}` · MCP tool `{pl.tool}`")
        if pl.subject:
            st.markdown(f"**Subject:** {ui.md_escape(pl.subject)}")
        st.markdown("**Included artifact revisions**")
        st.dataframe([{"artifact": i.label, "revision": i.revision, "state": i.state,
                       "included": i.included, "SHA-256": ui.sha_short(i.content_sha256)}
                      for i in pl.items], hide_index=True, width="stretch")
        st.markdown("**Exact rendered payload**")
        ui.plain_block(pl.text, height=320)
    auth = pv.authorization
    st.markdown("**Authorization:** " + (
        f"{ui.status_text(auth['status'])} by {auth['approver_id']} · expires "
        f"{auth['expires_at']} · matches current payload: "
        f"{'yes' if auth['matches_current_payload'] else 'NO'}" if auth else "none"))
    confirm = st.checkbox("I verified this exact destination and payload",
                          key=f"confirm:{action.value}")
    if st.button("Authorize this action only", key=f"authorize:{action.value}",
                 disabled=not (pv.can_authorize and confirm)):
        try:
            gw.authorize(op, choice, action, expected_payload_sha256=pl.payload_sha256)  # type: ignore[union-attr]
            _notice("success", "Authorized. Nothing has been executed.")
        except AppError as exc:
            _fail(exc)

    st.markdown("**Execution** (separate step)")
    # Phase 8.1: the persistent ledger is authoritative. Re-read it here (never reuse a snapshot
    # from an earlier or concurrent script run).
    execs = gw.executions(authorization_id=auth["authorization_id"]) if auth else []
    unknown = [e for e in execs if e["status"] == "outcome_unknown"]
    running = in_flight(execs)
    if unknown:
        st.error("An earlier execution has an unknown outcome. Check the destination, then "
                 "reconcile it in the Execution ledger tab. Retrying is not offered.")
    if running:
        e = running[-1]
        st.info(f"Execution in progress: `{e['execution_id']}` ({e['mode']}, {e['status']} since "
                f"{e['reserved_at']}). Execution controls stay disabled until the ledger records "
                "a result. Nothing is retried automatically.")
        if st.button("Refresh execution status", key=f"refresh:{action.value}"):
            st.rerun()
    if execs and (hint := execution_guidance(execs[-1]["error_code"])):
        st.error(f"Latest attempt {execs[-1]['attempt']} ({execs[-1]['mode']}) failed with "
                 f"`{execs[-1]['error_code']}`. {hint}")
    modes = {"disabled": [], "dry_run": ["dry_run"],
             "live": ["dry_run", "live"]}[settings.external_action_mode.value]
    usable = bool(auth and auth["status"] == "approved" and auth["matches_current_payload"]
                  and not auth["expired"]) and not unknown and not running
    mode = st.selectbox("Execution mode", modes or ["disabled"], key=f"mode:{action.value}",
                        disabled=not modes)
    if mode == "dry_run":
        ui.data_label("dry_run")
    # Widget keys carry a ledger-derived nonce: once any attempt is recorded, a click queued
    # against an older render (double click, concurrent rerun) matches no widget and is ignored,
    # and the LIVE confirmation must be ticked again for every new attempt.
    nonce = execution_nonce(execs)
    live_ok = mode != "live" or st.checkbox("Execute LIVE against Google Workspace",
                                            key=f"live:{action.value}:{nonce}")
    if st.button("Execute", key=f"execute:{action.value}:{nonce}",
                 disabled=not (modes and usable and live_ok)):
        progress = st.empty()
        progress.info("Execution in progress — the ledger reserves the attempt before anything "
                      "is sent. Do not refresh or close this page.")
        try:
            with st.spinner(f"Executing {action.value} ({mode})…"):
                r = gw.execute(op, auth["authorization_id"], mode=mode)  # type: ignore[index]
            msg = {"dry_run_completed": "Dry run recorded — nothing was sent.",
                   "succeeded": "Delivered (verified server result).",
                   "outcome_unknown": "Outcome unknown — check the destination, then reconcile "
                                      "in the Execution ledger tab.",
                   "failed": f"Failed safely ({r.error_code})."}[r.status]
            if r.status == "failed" and (hint := execution_guidance(r.error_code)):
                msg += " " + hint
            _notice("success" if r.status in ("succeeded", "dry_run_completed") else "warning",
                    msg)
        except AppError as exc:
            codes = getattr(exc, "codes", None) or []
            hints = [h for c in codes if (h := execution_guidance(c))]
            base = (f"Execution refused. Reason: {', '.join(codes)}." if codes
                    else exc.public_message)
            # Rerun so the table below shows the current ledger, never a stale snapshot.
            _notice("error", " ".join([base, *hints]))
        progress.empty()
    if execs:
        st.dataframe([{k: e[k] for k in ("execution_id", "attempt", "mode", "status",
                                         "error_code", "reserved_at", "completed_at")}
                      for e in execs], hide_index=True, width="stretch")
        st.caption("Current state from the persistent execution ledger.")


tabs = st.tabs(["Investor replies", "Weekly pulses", "Canonical explainers",
                "Approved artifacts", "Revision history", "Google Docs delivery",
                "Gmail draft delivery", "Execution ledger"])
with tabs[0]:
    st.caption("Approved or rejected investor replies are final under the current "
               "implementation; edit a reply while it is still awaiting review.")
    pending_tab(TargetType.REPLY_DRAFT, "No investor reply is awaiting a decision.")
with tabs[1]:
    pending_tab(TargetType.WEEKLY_PULSE, "No weekly pulse is awaiting a decision.")
with tabs[2]:
    st.caption("Approving an explainer makes it eligible for reuse only while its sources stay "
               "verified and fresh; it never approves any reply that reuses it.")
    pending_tab(TargetType.CANONICAL_EXPLAINER, "No canonical explainer is awaiting a decision.")
with tabs[3]:
    decided = rm.approved_artifacts(storage)
    st.markdown("**Content decisions**")
    if decided:
        st.dataframe(decided, hide_index=True, width="stretch")
    else:
        st.caption("No content decision recorded.")
    st.markdown("**External action authorizations**")
    auths = rm.action_authorizations(storage)
    if auths:
        st.dataframe(auths, hide_index=True, width="stretch")
    else:
        st.caption("No action authorization recorded.")
with tabs[4]:
    targets = rm.revision_targets(storage)
    if not targets:
        ui.empty_state("No revision history yet.", "Open an item for review to start one.")
    else:
        by_key = {f"{x['target_type']} · {x['target_id']}": x for x in targets}
        if st.session_state.get("hist:target") not in by_key:
            st.session_state.pop("hist:target", None)
        chosen = st.selectbox("Artifact", list(by_key), key="hist:target")
        t = by_key.get(chosen, targets[0])
        revs = svc.revisions(t["target_type"], t["target_id"])
        st.dataframe([{k: r.get(k) for k in ("revision", "author", "status", "content_sha256",
                                             "created_at")} for r in revs],
                     hide_index=True, width="stretch")
        if len(revs) > 1:
            numbers = [r["revision"] for r in revs]
            d1, d2 = st.columns(2)
            frm = d1.selectbox("From revision", numbers, index=len(numbers) - 2, key="hist:from")
            to = d2.selectbox("To revision", numbers, index=len(numbers) - 1, key="hist:to")
            if frm != to:
                st.code(svc.diff(t["target_type"], t["target_id"], frm, to) or "(no change)",
                        language="diff")
        edits = svc.edits_for(t["target_type"], t["target_id"])
        if edits:
            st.markdown("**Edits**")
            st.dataframe([{k: e[k] for k in ("from_revision", "to_revision", "editor_id",
                                             "created_at", "invalidated_approvals")}
                          for e in edits], hide_index=True, width="stretch")
        st.markdown("**Approval records**")
        st.dataframe([{k: a[k] for k in ("approval_kind", "action_type", "content_revision",
                                         "status", "approver_id", "decided_at",
                                         "invalidation_reason")}
                      for a in svc.approvals_for(t["target_type"], t["target_id"])],
                     hide_index=True, width="stretch")
with tabs[5]:
    st.caption("Appends the approved package to the configured Google Doc. Independent of Gmail.")
    delivery_tab(ActionType.GOOGLE_DOCS_APPEND)
with tabs[6]:
    st.caption("Creates a Gmail **draft** only — this application never sends email. "
               "Independent of Google Docs.")
    delivery_tab(ActionType.GMAIL_CREATE_DRAFT)
with tabs[7]:
    rows = gw.executions()
    if not rows:
        ui.empty_state("No executions recorded.")
    else:
        st.dataframe([{k: e[k] for k in ("execution_id", "action_type", "mode", "status",
                                         "attempt", "content_revision", "error_code",
                                         "reserved_at", "completed_at", "reconciled_by")}
                      for e in rows], hide_index=True, width="stretch")
        st.caption("Dry runs perform no network call and are never deliveries.")
    for e in rows:
        if e["status"] == "outcome_unknown":
            with st.container(border=True):
                st.error(f"Reconciliation required for `{e['execution_id']}` "
                         f"({e['action_type']}). Check the Google Doc or Gmail Drafts first.")
                c1, c2 = st.columns(2)
                for col, outcome, label in ((c1, "confirmed_written",
                                             "I confirmed it was written"),
                                            (c2, "confirmed_not_written",
                                             "I confirmed nothing was written")):
                    if col.button(label, key=f"{outcome}:{e['execution_id']}"):
                        try:
                            gw.reconcile(op, e["execution_id"], outcome)
                            _notice("success", "Reconciled.")
                        except AppError as exc:
                            _fail(exc)
storage.close()
