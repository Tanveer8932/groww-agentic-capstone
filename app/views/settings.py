"""Settings — read-only, non-sensitive configuration and integration readiness.

Secrets are shown only as configured / not configured. There is no form to change credentials:
configuration comes from environment variables (see ``.env.example`` and
``docs/live-integration-setup.md``).
"""

from __future__ import annotations

import streamlit as st

from groww_capstone.ui import components as ui
from groww_capstone.ui import readmodels as rm
from groww_capstone.ui.runtime import index_status, settings_or_stop, storage_or_stop

ui.page_header("Settings", "Read-only configuration and readiness. Change configuration through "
               "environment variables, never through this page.")

settings = settings_or_stop()
storage = storage_or_stop(settings)
try:
    schema_version = storage.db.schema_version()
    mcp_evidence = rm.live_mcp_evidence(storage)
    sched = rm.scheduler_view(storage, settings)
finally:
    storage.close()
summary = settings.safe_summary()
ops = rm.operator_count(settings)


def yes(flag: bool) -> str:
    return "configured" if flag else "not configured"


st.subheader("Application")
st.dataframe([
    {"setting": "Application environment", "value": summary["app_env"]},
    {"setting": "Database backend", "value": summary["database_backend"]},
    {"setting": "Database schema version", "value": str(schema_version)},
    {"setting": "Runtime data inside OneDrive", "value": str(summary["runtime_dir_in_onedrive"])},
    {"setting": "Application timezone", "value": summary["app_timezone"]},
    {"setting": "Review mode", "value": summary["review_mode"]},
    {"setting": "Minimum reviews for a pulse", "value": str(summary["min_reviews_for_pulse"])},
    {"setting": "Source freshness policy", "value": f"{settings.source_freshness_days} days"},
    {"setting": "Demonstration database", "value": "yes" if rm.demo_marker(settings) else "no"},
], hide_index=True, width="stretch")

st.subheader("Models")
st.dataframe([
    {"setting": "LLM provider", "value": summary["llm_provider"]},
    {"setting": "LLM model", "value": summary["llm_model"]},
    {"setting": "Groq API key", "value": yes(summary["groq_api_key_set"])},
    {"setting": "RAG LLM agents", "value": "enabled" if summary["rag_use_llm"] else "disabled"},
    {"setting": "Weekly LLM agents",
     "value": "enabled" if summary["weekly_use_llm"] else "disabled"},
    {"setting": "Embedding model", "value": summary["embedding_model"]},
    {"setting": "Retrieval top-k / retries",
     "value": f"{summary['retrieval_top_k']} / {summary['max_retrieval_retries']}"},
], hide_index=True, width="stretch")

st.subheader("Approvals and delivery")
st.dataframe([
    {"setting": "Operator accounts", "value": (
        "invalid configuration" if ops is None else
        f"{ops} configured" if ops else "not configured")},
    {"setting": "Operator session lifetime", "value":
        f"{settings.operator_session_ttl_minutes} minutes"},
    {"setting": "External execution mode", "value": summary["external_action_mode"]},
    {"setting": "MCP endpoint", "value": yes(summary["mcp_endpoint_set"])},
    {"setting": "MCP bearer token", "value": yes(summary["mcp_bearer_token_set"])},
    {"setting": "Google Docs destination", "value": yes(summary["google_docs_destination_set"])},
    {"setting": "Gmail draft recipients", "value": yes(summary["gmail_destination_set"])},
], hide_index=True, width="stretch")

st.subheader("Weekly scheduling")
last = sched["last_scheduler_triggered_run"]
st.dataframe([
    {"setting": "Schedule (configuration)", "value": sched["schedule_spec"]},
    {"setting": "Target period", "value": sched["target_rule"] + " · live reviews only"},
    {"setting": "Entry point", "value": "python -m groww_capstone.jobs.scheduler tick"},
    {"setting": "External trigger", "value": {
        "not_declared": "not configured (deployment is Phase 10)",
        "declared_not_verified": f"declared as {sched['platform_declared']} · not verified"}[
        sched["external_trigger_configured"]]},
    {"setting": "Computed next slot (UTC, from configuration)",
     "value": sched["computed_next_slot_utc"] + " → " + sched["computed_next_target_week"]},
    {"setting": "Last scheduler-triggered run", "value": (
        f"{last['iso_week']} · {last['status']}" + (f" ({last['reason_code']})"
                                                     if last["reason_code"] else "")
        if last else "none recorded")},
], hide_index=True, width="stretch")
st.caption("The computed slot is arithmetic on the configuration; it is not evidence that an "
           "external trigger exists. Evidence is a persisted scheduler run.")

st.subheader("Readiness")
chunks, index_error, _ = index_status(settings)
ui.health_list(rm.integration_health(settings, database_ok=True, schema_version=schema_version,
                                     index_chunks=chunks, index_error=index_error,
                                     operator_count=ops,
                                     mcp_evidence=mcp_evidence, scheduler=sched))
st.info("To prepare live testing, follow `docs/live-integration-setup.md`. Live Groq calls and "
        "Google Workspace actions require explicit opt-in flags and separate authorization.")
