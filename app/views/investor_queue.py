"""Investor Queue — submit, process and inspect investor questions (Phases 4–6 services).

Every reply is a draft awaiting human review. Approve / Edit / Reject live only in the
authenticated Approval Center. Privacy: the question box clears on submit and its text is never
shown back; only the privacy-sanitized stored text, IDs and codes are displayed, as plain text.
Filters match safe stored metadata only (never question text). Nothing goes into query parameters.
"""

from __future__ import annotations

import secrets

import streamlit as st

from groww_capstone.errors import AppError
from groww_capstone.feedback.integration_views import investor_knowledge_path
from groww_capstone.investor.drafts import customer_text
from groww_capstone.investor.runtime import build_service
from groww_capstone.models.enums import QuestionOrigin
from groww_capstone.ui import components as ui
from groww_capstone.ui import readmodels as rm
from groww_capstone.ui.runtime import knowledge, settings_or_stop, storage_or_stop

ui.page_header("Investor Queue", "Submit investor questions about the registered mutual fund "
               "schemes, process them through Orchestrator → Agentic RAG → Independent Reviewer, "
               "and inspect each draft. Every reply waits for a human decision in the Approval "
               "Center.")

settings = settings_or_stop()
kn = knowledge(settings)
if kn.index is None:
    st.warning("The official source index is unavailable, so factual questions receive an "
               "explicit insufficient-evidence fallback. Build it with "
               "`python -m groww_capstone.jobs.index build`.")
if "client_token" not in st.session_state:  # random, not derived from user data
    st.session_state["client_token"] = secrets.token_hex(16)

storage = storage_or_stop(settings)
service = build_service(settings, storage, kn)

# ------------------------------------------------------------------ intake
left, right = st.columns([3, 2], gap="large")
with left, st.container(border=True):
    st.markdown("**Ask a question**")
    with st.form("submit_question", clear_on_submit=True):
        text = st.text_area("Investor question", max_chars=2000, height=110,
                            help="Do not include PAN, Aadhaar, account or folio numbers, phone "
                                 "numbers, email addresses, or OTPs. Detected identifiers are "
                                 "removed before storage; identifier-only input is rejected.")
        origin = st.selectbox(
            "Origin", [QuestionOrigin.SYNTHETIC_FIXTURE.value, QuestionOrigin.USER_SUBMITTED.value],
            format_func=lambda v: {"synthetic_fixture": "Synthetic demonstration question",
                                   "user_submitted": "User-submitted question"}[v])
        submitted = st.form_submit_button("Submit question", type="primary")
    if submitted:
        result = service.submit(text, QuestionOrigin(origin),
                                client_token=st.session_state["client_token"])
        del text  # never echoed
        if result.accepted:
            st.success(f"{result.public_message} Question ID: `{result.question_id}`"
                       + (" · identifiers were removed before storage" if result.was_redacted
                          else "") + ("" if result.created else " · already submitted"))
            st.session_state["selected_question"] = result.question_id
        else:
            st.error(result.public_message)
with right, st.container(border=True):
    st.markdown("**Queue status**")
    counts = storage.investor_queue.counts_by_status()
    if counts:
        for status, n in sorted(counts.items()):
            st.markdown(f"{ui.status_text(status)}: **{n}**")
    else:
        st.caption("The queue is empty.")
    if st.button("Process pending questions", disabled=not counts.get("pending")):
        try:
            outcomes = service.process_pending(limit=20)
            st.session_state["queue_notice"] = (
                f"Processed {len(outcomes)} question(s)." if outcomes else "Nothing pending.")
        except AppError as exc:
            ui.safe_error(exc)
        st.rerun()
if notice := st.session_state.pop("queue_notice", None):
    st.success(notice)

# ------------------------------------------------------------------ queue table
st.subheader("Questions")
f1, f2, f3 = st.columns([2, 2, 3])
statuses = f1.multiselect("Status", sorted({*counts, "pending", "awaiting_human_review",
                                            "failed"}), format_func=ui.status_text)
origins = f2.multiselect("Origin", ["synthetic_fixture", "user_submitted"])
search = f3.text_input("Filter by ID, topic, scheme, plan or week",
                       help="Matches stored metadata only, never question text.")
rows = rm.question_rows(storage, statuses=statuses, origins=origins, search=search)
if not rows:
    ui.empty_state("No questions match." if counts else "No questions yet.",
                   None if counts else "Submit a question above.")
    storage.close()
    st.stop()

st.dataframe([{
    "question": r["question_id"], "status": ui.status_text(r["status"]),
    "outcome": r["terminal_outcome"], "origin": ("synthetic" if r["origin"] ==
                                                 "synthetic_fixture" else "user"),
    "received (UTC)": r["received_at"], "IST week": r["iso_week"], "topic": r["topic"],
    "scheme": r["scheme_id"], "plan": r["plan_type"], "attempts": r["attempt_count"]}
    for r in rows], hide_index=True, width="stretch")

ids = [r["question_id"] for r in rows]
default = st.session_state.get("selected_question")
selected = st.selectbox("Inspect question", ids, index=ids.index(default) if default in ids else 0)
q = storage.investor_queue.get(selected)

# ------------------------------------------------------------------ detail
if q is not None:
    with st.container(border=True):
        h1, h2, h3 = st.columns([3, 2, 2], vertical_alignment="center")
        h1.markdown(f"**Question** `{q.question_id}`")
        with h2:
            ui.status_badge(q.status.value)
        with h3:
            ui.data_label("synthetic" if q.origin.value == "synthetic_fixture" else "live")
        st.caption(f"Received (IST week) {q.iso_week} · privacy-sanitized stored text:")
        ui.plain_block(q.text)
        if q.status.value == "pending" and st.button("Process this question", type="primary"):
            try:
                out = service.process_question(selected)
                st.session_state["queue_notice"] = f"Processing finished: {out.status}."
            except AppError as exc:
                ui.safe_error(exc)
            st.rerun()

    view = storage.investor_queue.draft_for_question(selected)
    if view is None:
        ui.empty_state("No draft yet.", "Process the question to run the agents.")
    else:
        kp = investor_knowledge_path(storage, selected)
        mode = rm.answer_mode(view)
        tab_draft, tab_review, tab_path, tab_note = st.tabs(
            ["Customer-facing draft", "Independent reviewer", "Execution path",
             "Internal routing note"])
        with tab_draft:
            c1, c2, c3 = st.columns(3)
            c1.markdown(f"**Draft kind:** {ui.md_escape(view['kind'])}")
            c2.markdown(f"**Answer path:** {rm.ANSWER_MODES.get(mode or '', mode)}")
            with c3:
                ui.status_badge(view["status"])
            st.caption("Exact customer-facing text (routing note excluded):")
            ui.plain_block(customer_text(view))
            if view["citation_url"]:
                st.markdown("**Official citation**")
                ui.citation(view["citation_title"], view["citation_url"],
                            revision=view["citation_source_revision"],
                            last_checked=view["sources_last_updated"])
                st.caption(f"Last-updated footer: {view['sources_last_updated']}")
            elif view["kind"] == "factual":
                st.error("Factual draft without a citation — it cannot be approved.")
            if view["educational_url"]:
                st.markdown("**Official educational page**")
                ui.citation(view["educational_title"], view["educational_url"])
            if mode == "canonical_reuse":
                with st.container(border=True):
                    st.markdown("**Canonical explainer reuse**")
                    st.markdown(f"Explainer `{kp['explainer_id']}` · revision "
                                f"**{kp['explainer_revision']}** · fresh retrieval calls "
                                f"**{kp['fresh_retrieval_attempts']}** · reviewer verdict "
                                f"*{ui.status_text(kp['reviewer_verdict'])}*")
                    st.caption("The citation is the explainer's original official source. "
                               "Approving the explainer does not approve this reply.")
            else:
                st.caption(f"Fresh retrieval attempts: {view['retrieval_attempts']}"
                           + (f" · canonical reuse not used: {kp['canonical_unavailable_reason']}"
                              if kp["canonical_unavailable_reason"] else ""))
            if view["documents_attempted"]:
                st.caption("Documents searched: " + "; ".join(
                    ui.md_escape(d) for d in view["documents_attempted"]))
            if view["clarification_options"]:
                st.caption("Options offered: " + ", ".join(
                    ui.md_escape(o) for o in view["clarification_options"]))
            st.info("Approve, edit, or reject this draft in the **Approval Center** (operator "
                    "sign-in required). Approved or rejected replies are final.")
        with tab_review:
            reviews = storage.investor_queue.reviews_for_draft(view["draft_id"])
            if not reviews:
                st.caption("No independent review recorded.")
            for rv in reviews:
                st.markdown(f"**Round {rv['review_round']}** (revision {rv['revision']})")
                ui.status_badge(rv["verdict"])
                st.dataframe([{"check": k.replace("_status", ""), "status": rv[k]} for k in (
                    "grounding_status", "citation_status", "compliance_status",
                    "responsiveness_status", "privacy_status")] + [
                    {"check": "llm_second_opinion", "status": rv["llm_opinion"]}],
                    hide_index=True, width="stretch")
                ui.reviewer_sections(rv["findings"])
        with tab_path:
            for run in storage.investor_queue.runs_for_question(selected):
                st.markdown(f"**Attempt {run['attempt']}** · outcome "
                            f"`{run['outcome']}` · retrievals {run['retrieval_attempts']} · "
                            f"reviewer revisions {run['reviewer_revisions']} · LLM requests "
                            f"{run['llm_requests']}")
                ui.agent_path(rm.execution_path(run["trace"]))
            st.caption("Only stages recorded in the persisted trace are shown.")
        with tab_note:
            st.warning("Internal only — never sent to the investor.")
            ui.plain_block(view["routing_note"])
storage.close()
