"""Evaluations — read-only view of the evaluation result files already in ``eval/results``.

Nothing is computed or re-run here, and no file is written. Missing files are shown as
unavailable. First-run (official) results are distinguished from post-fix re-runs. The Phase 9
assembled-system evaluation is read from ``eval/results/phase9_evaluation_v1.json`` when present.
"""

from __future__ import annotations

import json

import streamlit as st

from groww_capstone.ui import components as ui
from groww_capstone.ui import readmodels as rm

ui.page_header("Evaluations", "Results of the evaluations run in Phases 3–9, read directly from "
               "the stored result files. Each result states its split and the data behind it.")

# ------------------------------------------------------------------ Phase 9 (assembled system)
st.subheader("Assembled-system evaluation (Phase 9)")
p9 = rm.load_result(rm.PHASE9_RESULTS_FILE)
if p9 is None:
    st.info("The Phase 9 assembled-system result file is not available "
            f"(`eval/results/{rm.PHASE9_RESULTS_FILE}`).")
else:
    ui.data_label("synthetic")
    ui.data_label("historical")
    ui.data_label("dry_run")
    if isinstance(p9.get("label"), str):
        st.caption(f"Recorded label: {ui.md_escape(p9['label'])}")
    st.dataframe(rm.phase9_rows(p9), hide_index=True, width="stretch")
    claim_rows = rm.phase9_claim_rows(p9)
    with st.expander(f"Claim-level grounding and compliance ({len(claim_rows)} claims)"):
        st.caption("Official-source claims cite a source revision and exact excerpt; review "
                   "observations cite opaque internal review IDs. Failed claims are listed, "
                   "never removed.")
        st.dataframe(claim_rows, hide_index=True, width="stretch")
    priv = p9.get("privacy") or {}
    with st.expander("Privacy canaries (fictional values; never displayed)"):
        st.markdown(f"Variants tested: **{priv.get('variants_tested', 'unavailable')}** · "
                    f"leaks found: **{priv.get('leaks_found', 'unavailable')}**")
        st.dataframe([{"boundary": k, "categories found": ", ".join(v) or "none"}
                      for k, v in (priv.get("scans") or {}).items()],
                      hide_index=True, width="stretch")
        st.dataframe(priv.get("detector_by_variant") or [], hide_index=True, width="stretch")
        if priv.get("limitations"):
            st.caption(ui.md_escape(priv["limitations"]))
    with st.expander("Edit isolation and bidirectional evidence (raw)"):
        st.code(json.dumps({"edit_isolation": p9.get("edit_isolation"),
                            "direction_a": p9.get("direction_a"),
                            "direction_b": p9.get("direction_b")},
                           indent=2, ensure_ascii=False, default=str)[:20000], language="json")
st.info("Live Google Workspace evidence comes only from the runtime execution ledger (Phase 8.1, "
        "one Docs append and one Gmail draft). Every other external operation shown here is a "
        "dry run or mocked.")

st.subheader("Key results")
topic_rows = rm.eval_topic_rows()
st.dataframe(topic_rows, hide_index=True, width="stretch",
             height=36 * (len(topic_rows) + 1) + 4)
st.caption("`passed/n (rate)` as recorded. Development results were tuned against; holdout "
           "results are first runs; post-fix re-runs are regression evidence only.")

with st.container(border=True):
    st.markdown("**How to read the labels**")
    st.markdown(
        "- **development** — the set used while building (tuned against).\n"
        "- **holdout** — original first run on unseen items; never overwritten.\n"
        "- **regression** — re-runs, including post-fix re-runs on already-seen items.\n"
        "- **demonstration** — scripted isolated runs (synthetic questions; test or fixture "
        "approvals; mocked or dry-run delivery).\n"
        "- **live** — genuine external operations run by the operator (Phase 8.1: one Docs "
        "append and one Gmail draft); the dashboard's live status comes from the ledger.\n"
        "- Data: *synthetic* questions and fixtures, *real historical* Google Play reviews, and "
        "the *real* registered official corpus. External: *mocked* (fake MCP transport) and "
        "*dry run* (no network).")

st.subheader("Result files")
splits = sorted({e.split for e in rm.EVAL_CATALOG})
f_split = st.multiselect("Split", splits)
for entry in rm.EVAL_CATALOG:
    if f_split and entry.split not in f_split:
        continue
    data = rm.load_result(entry.file)
    with st.expander(f"{entry.phase} · {entry.title}"):
        a, b, c = st.columns(3)
        with a:
            ui.badge(entry.split, "info" if entry.split == "holdout" else "neutral")
        with b:
            ui.badge("post-fix re-run" if "postfix" in entry.file else "first run",
                     "neutral" if "postfix" in entry.file else "info")
        with c:
            if entry.external in ("mocked", "dry_run"):
                ui.data_label(entry.external)
        st.caption(f"`eval/results/{entry.file}` · data: {entry.data}"
                   + (f" · {entry.note}" if entry.note else ""))
        if data is None:
            st.warning("Result file unavailable.")
            continue
        if isinstance(data.get("label"), str):
            st.caption(f"Recorded label: {ui.md_escape(data['label'])}")
        rows = rm.metric_rows(data)
        if rows:
            st.dataframe(rows, hide_index=True, width="stretch")
        if st.toggle("Show raw JSON", key=f"raw:{entry.file}"):
            st.code(json.dumps(data, indent=2, ensure_ascii=False)[:20000], language="json")

st.subheader("Test suite evidence")
st.markdown("Offline automated tests: run `python -m pytest`. Test counts are reported in each "
            "phase report and `docs/ui-testing.md`; this page does not run tests.")
