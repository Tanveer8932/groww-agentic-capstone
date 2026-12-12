"""Overview — live application state, the two connected loops, and integration health.

Every number is queried at render time from the repositories (``ui.readmodels``); nothing is
hard-coded. Synthetic question counts are shown separately from user-submitted ones.
"""

from __future__ import annotations

import streamlit as st

from groww_capstone.ui import components as ui
from groww_capstone.ui import readmodels as rm
from groww_capstone.ui.runtime import index_status, settings_or_stop, storage_or_stop

ui.page_header("Overview", "Current state of the investor response loop, the weekly feedback "
               "loop, the human approval gate, and the integrations behind them.")

settings = settings_or_stop()
storage = storage_or_stop(settings)
try:
    m = rm.overview_metrics(storage)
    schema_version = storage.db.schema_version()
    verified, registered = rm.verified_source_count(storage)
    mcp_evidence = rm.live_mcp_evidence(storage)
    sched = rm.scheduler_view(storage, settings)
    synthetic_reviews = rm.synthetic_fixture_reviews(storage)
finally:
    storage.close()

origin = m["questions_by_origin"]
synthetic = origin.get("synthetic_fixture", 0)
genuine = m["questions_total"] - synthetic

# ------------------------------------------------------------------ investor loop
st.subheader("Investor response loop")
c = st.columns(5)
with c[0]:
    ui.metric_card("Accepted questions", m["questions_total"],
                   help=f"{genuine} user-submitted · {synthetic} synthetic demonstration")
with c[1]:
    ui.metric_card("Pending processing", m["questions_pending"])
with c[2]:
    ui.metric_card("Drafts awaiting review", m["drafts_awaiting_review"])
with c[3]:
    ui.metric_card("Approved drafts", m["drafts_approved"])
with c[4]:
    ui.metric_card("Rejected drafts", m["drafts_rejected"])
if synthetic:
    ui.data_label("synthetic")
    st.caption(f"{synthetic} of {m['questions_total']} stored questions are synthetic "
               "demonstration fixtures and are never counted as investor activity.")

# ------------------------------------------------------------------ feedback loop
st.subheader("Weekly feedback loop")
c = st.columns(5)
with c[0]:
    ui.metric_card("Historical reviews", m["historical_reviews"],
                   help="Imported historical Google Play reviews (past period, not current)")
with c[1]:
    ui.metric_card("Live reviews · this week",
                   m["live_reviews_by_week"][m["current_week"]],
                   help=f"Current IST week {m['current_week']}")
with c[2]:
    ui.metric_card("Live reviews · last week",
                   m["live_reviews_by_week"][m["previous_week"]],
                   help=f"Previous IST week {m['previous_week']}")
with c[3]:
    ui.metric_card("Weekly runs", m["weekly_runs"])
with c[4]:
    ui.metric_card("Pulses to approve", m["pulses_pending"])
ui.data_label("historical")
if synthetic_reviews:
    ui.data_label("synthetic")
    st.caption(f"{synthetic_reviews} of {m['historical_reviews']} stored reviews come from "
               "SYNTHETIC fixture imports (labelled `synthetic-*`), not from real users.")
latest = m["latest_run"]
if latest:
    st.markdown(f"**Latest weekly run:** {ui.md_escape(latest['iso_week'])} · "
                f"{ui.md_escape(latest['mode'])} mode · run status "
                f"*{ui.status_text(latest['status'])}* · pulse "
                + (f"revision {latest['pulse_revision']} *{ui.status_text(latest['pulse_status'])}*"
                   if latest["pulse_status"] else "*not produced*"))
else:
    ui.empty_state("No weekly run yet.", "Open Weekly Pulse to analyse a week.")
last_sched = sched["last_run"]
st.markdown(
    "**Weekly scheduler:** " + ui.md_escape(sched["schedule_spec"]) + " · external trigger "
    + ("*not configured*" if sched["external_trigger_configured"] == "not_declared"
       else "*declared, not verified*") + " · last scheduled slot: "
    + (f"{ui.md_escape(last_sched['iso_week'])} *{ui.status_text(last_sched['status'])}*"
       + (f" ({ui.md_escape(last_sched['reason_code'])})" if last_sched["reason_code"] else "")
       + f" via {ui.md_escape(last_sched['trigger_source'])}"
       if last_sched else "*none recorded*"))

# ------------------------------------------------------------------ knowledge and approvals
st.subheader("Knowledge and approvals")
c = st.columns(5)
with c[0]:
    ui.metric_card("Verified sources", f"{verified} / {registered}")
with c[1]:
    ui.metric_card("Pending explainers", m["explainers_pending"])
with c[2]:
    ui.metric_card("Approved explainers", m["explainers_approved"],
                   help="Approved revisions; reuse also requires fresh sources (see Canonical "
                        "Library)")
with c[3]:
    ui.metric_card("Awaiting authorization", m["pulses_awaiting_authorization"],
                   help="Approved pulses × (Docs, Gmail) without an action authorization")
with c[4]:
    ui.metric_card("Authorized, not executed", m["authorizations_unexecuted"])
execs = m["executions_by_status"]
st.markdown("**External executions:** " + (
    " · ".join(f"{ui.md_escape(k.replace(':', ' / '))}: {v}" for k, v in sorted(execs.items()))
    if execs else "none recorded"))

# ------------------------------------------------------------------ workflow
st.subheader("How the two loops connect")
st.graphviz_chart("""
digraph G {
  rankdir=LR; bgcolor="transparent"; nodesep=0.35; ranksep=0.45;
  node [shape=box, style="rounded,filled", fillcolor="#FFFFFF", color="#CBD5E1",
        fontname="Helvetica", fontsize=11, fontcolor="#1B2430"];
  edge [color="#64748B", fontname="Helvetica", fontsize=9, fontcolor="#64748B"];
  subgraph cluster_inv { label="Investor response loop"; fontname="Helvetica"; fontsize=11;
    color="#E2E8F0"; q [label="Investor question\\n(privacy guard)"]; o [label="Orchestrator"];
    r [label="Agentic RAG\\n(official sources)"]; v [label="Independent Reviewer"]; }
  subgraph cluster_week { label="Weekly feedback loop"; fontname="Helvetica"; fontsize=11;
    color="#E2E8F0"; rv [label="Play Store reviews\\n(privacy guard)"];
    th [label="Themes, quotes,\\nactions"]; p [label="Weekly pulse"];
    ex [label="Canonical explainer\\n(2 official sources)"]; }
  gate [label="Human approval gate\\n(authenticated operator)", fillcolor="#E6F7F2",
        color="#00B386"];
  d [label="Separate Docs / Gmail\\nauthorization (draft only)"];
  q -> o -> r -> v -> gate; rv -> th -> p -> gate; th -> ex -> gate;
  q -> p [label="≥5 recurring\\nquestions", style=dashed];
  gate -> r [label="approved explainer\\nreused", style=dashed];
  gate -> d;
}
""", width="stretch")

# ------------------------------------------------------------------ health
st.subheader("Integration health")
chunks, index_error, _ = index_status(settings)
ui.health_list(rm.integration_health(
    settings, database_ok=True, schema_version=schema_version, index_chunks=chunks,
    index_error=index_error, operator_count=rm.operator_count(settings),
    mcp_evidence=mcp_evidence, scheduler=sched))
st.caption("A configured integration is not a verified one. Google Workspace (MCP) is shown as "
           "live verified only from succeeded live executions in this database's execution "
           "ledger; no live Groq validation is persisted by this application.")

# ------------------------------------------------------------------ quick navigation
st.subheader("Go to")
links = [("views/investor_queue.py", "Investor Queue"), ("views/weekly_pulse.py", "Weekly Pulse"),
         ("views/canonical_library.py", "Canonical Library"),
         ("views/approval_center.py", "Approval Center"),
         ("views/official_sources.py", "Official Sources"), ("views/evaluations.py", "Evaluations")]
cols = st.columns(len(links))
for col, (path, label) in zip(cols, links, strict=True):
    with col:
        try:
            st.page_link(path, label=label)
        except Exception:  # noqa: BLE001 - only when the page runs outside the navigation shell
            st.caption(label)
