"""Weekly Pulse — review analytics, the weekly pulse, recurring investor questions, and canonical
explainer outcomes (Phases 5–6 services).

The run stops at the human approval gate: nothing here approves, publishes, appends to Docs, or
creates an email draft. Review quotes and investor questions are rendered as plain text. The pulse
is shown exactly as stored — it is never shortened to fit the layout — and its word count is
measured from that text.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import streamlit as st

from groww_capstone.errors import AppError
from groww_capstone.feedback import integration_views as iviews
from groww_capstone.feedback import views
from groww_capstone.feedback.ingestion import import_reviews_csv
from groww_capstone.feedback.runtime import build_weekly_service
from groww_capstone.feedback.service import WeeklyRunRequest
from groww_capstone.jobs.index import default_embedder
from groww_capstone.models.common import count_words
from groww_capstone.models.enums import DatasetKind
from groww_capstone.ui import components as ui
from groww_capstone.ui import readmodels as rm
from groww_capstone.ui.runtime import knowledge, settings_or_stop, storage_or_stop

MAX_WORDS = 250

ui.page_header("Weekly Pulse", "Turn one IST ISO week of Google Play reviews into themes, three "
               "verified quotes, three action proposals and a pulse of at most 250 words — with "
               "recurring investor questions and canonical explainers. Everything stops at the "
               "approval gate.")

settings = settings_or_stop()
kn = knowledge(settings)
storage = storage_or_stop(settings)
service = build_weekly_service(settings, storage, lambda: default_embedder(settings), kn)
if kn.index is None:
    st.warning("The official source index is unavailable, so canonical explainers will be "
               "blocked (`no_index`).")

with st.expander("Scheduled weekly runs (live data, previous complete IST week)"):
    sched = rm.scheduler_view(storage, settings)
    st.caption(f"Schedule: {ui.md_escape(sched['schedule_spec'])} · entry point "
               "`python -m groww_capstone.jobs.scheduler tick` · external trigger: "
               + ("not configured (Phase 10)" if sched["external_trigger_configured"] ==
                  "not_declared" else "declared, not verified")
               + ". Scheduled runs use live reviews only and stop at the approval gate.")
    if sched["recent_runs"]:
        st.dataframe([{k: r[k] for k in ("iso_week", "mode", "status", "reason_code",
                                         "trigger_source", "attempt_count",
                                         "window_review_count", "weekly_run_id",
                                         "finished_at")} for r in sched["recent_runs"]],
                     hide_index=True, width="stretch")
    else:
        st.caption("No scheduled run recorded in this database.")

# ------------------------------------------------------------------ data and period
with st.container(border=True):
    st.markdown("**Data and period**")
    c1, c2 = st.columns([2, 3])
    mode = DatasetKind(c1.segmented_control(
        "Dataset", [k.value for k in DatasetKind], default=DatasetKind.HISTORICAL.value,
        format_func=lambda v: {"historical": "Historical", "live": "Live"}[v]) or "historical")
    with c2:
        ui.data_label("historical" if mode is DatasetKind.HISTORICAL else "live")
        st.caption("Historical results describe a past period. Live runs with stale or missing "
                   "data return an explicit insufficient-data result; historical data is never "
                   "substituted.")
    weeks = rm.week_options(storage, mode.value)
    counts = dict(weeks)
    rng = storage.reviews.date_range(mode)
    if mode is DatasetKind.HISTORICAL:
        options = [w for w, _ in weeks]
    else:
        options = list(dict.fromkeys([*rm.recent_weeks(), *(w for w, _ in weeks)]))
    p1, p2, p3 = st.columns([2, 2, 2])
    week = p1.selectbox("IST ISO week", options or ["(no stored weeks)"],
                        index=options.index("2026-W35") if "2026-W35" in options else 0,
                        format_func=lambda w: f"{w} · {counts.get(w, 0)} stored reviews")
    previous = p2.checkbox("Use previous complete IST week", value=False, key="weekly:previous",
                           disabled=mode is DatasetKind.HISTORICAL,
                           help="Live mode only (the scheduler's default).")
    demo = p3.checkbox("Include SYNTHETIC demonstration questions",
                       help="Counts labelled synthetic question fixtures for the recurring-"
                            "question demonstration. They are never investor activity.")
    s1, s2, s3 = st.columns(3)
    s1.markdown(f"**Stored {mode.value} range:** "
                + (f"{rng[0]} to {rng[1]} (IST)" if rng else "no reviews stored"))
    s2.markdown(f"**Reviews in selected week:** {counts.get(week, 0)}")
    s3.markdown(f"**Minimum for a pulse:** {settings.min_reviews_for_pulse}")
    if st.button("Run weekly analysis", type="primary", disabled=not options):
        try:
            out = service.run(WeeklyRunRequest(mode, None if previous else week,
                                               trigger_source="ui",
                                               include_synthetic_questions=demo))
            st.session_state["weekly_run_id"] = out.run_id
            st.session_state["weekly_notice"] = (
                f"{'Reused the identical existing run' if out.reused else 'Run finished'}: "
                f"{ui.status_text(out.status)}.")
        except AppError as exc:
            ui.safe_error(exc)

    with st.expander("Import a review CSV (columns: reviewId, content, score, at)"):
        st.caption(f"Imported into the **{mode.value}** dataset. Rows are privacy-screened before "
                   "storage; rows with identifiers are rejected or redacted; raw files are never "
                   "kept.")
        upload = st.file_uploader("Review CSV", type=["csv"])
        if upload is not None and st.button("Import CSV"):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "upload.csv"
                path.write_bytes(upload.getvalue())
                try:
                    res = import_reviews_csv(path, storage=storage, dataset_kind=mode,
                                             source_label="streamlit-upload",
                                             live_max_age_days=settings.live_data_max_age_days)
                    dup = res.rows_duplicate_id + res.rows_duplicate_content + \
                        res.rows_already_stored
                    st.success(f"Imported {res.rows_imported} · rejected {res.rows_rejected} · "
                               f"duplicates {dup}.")
                except AppError as exc:
                    ui.safe_error(exc)
if notice := st.session_state.pop("weekly_notice", None):
    st.success(notice)

runs = views.list_runs(storage, 50)
if not runs:
    ui.empty_state("No weekly run yet.", "Choose a week and run the analysis.")
    storage.close()
    st.stop()

ids = [r["run_id"] for r in runs]
current = st.session_state.get("weekly_run_id", ids[0])
run_id = st.selectbox("Weekly run", ids, index=ids.index(current) if current in ids else 0,
                      format_func=lambda i: next(
                          f"{r['iso_week']} · {r['mode']} · analysis rev {r['analysis_revision']}"
                          f" · {ui.status_text(r['status'])}" for r in runs if r["run_id"] == i))
run = next(r for r in runs if r["run_id"] == run_id)
trace = views.traceability_view(storage, run_id)
qv = iviews.run_questions_view(storage, run_id)

# ------------------------------------------------------------------ run summary
st.subheader("Run summary")
k = st.columns(5)
with k[0]:
    ui.metric_card("Reviews in period", run["input_review_count"])
with k[1]:
    ui.metric_card("Eligible reviews", run["eligible_review_count"] or 0)
with k[2]:
    ui.metric_card("Excluded", len(trace["excluded"]), help="Duplicates, too short, unsafe, …")
with k[3]:
    ui.metric_card("Unclassified", len(trace["unclassified_review_ids"]))
with k[4]:
    ui.metric_card("External actions", run["external_actions"])
b1, b2, b3 = st.columns([2, 3, 3])
with b1:
    ui.status_badge(run["status"])
with b2:
    ui.data_label(run["mode"])
with b3:
    if qv.get("include_synthetic"):
        ui.data_label("synthetic")
st.caption(f"Period: {run['period_label']} · trigger {run['trigger']} · clustering "
           f"{run['clustering_method']} · LLM requests {run['llm_requests']}")
if run["status"] == "insufficient_data":
    st.error(f"Insufficient data (`{run['insufficient_reason']}`). No pulse was produced.")
elif run["status"] == "failed":
    st.error(f"The run failed safely (`{run['error_code']}`).")
elif run["awaiting_human_approval"]:
    st.info("Awaiting human approval in the Approval Center. Nothing has been delivered.")
if trace["excluded"]:
    reasons: dict[str, int] = {}
    for r in trace["excluded"].values():
        reasons[str(r)] = reasons.get(str(r), 0) + 1
    st.caption("Exclusions: " + ", ".join(f"{ui.md_escape(k)} {v}" for k, v in reasons.items()))

tab_themes, tab_pulse, tab_questions, tab_explainers, tab_findings = st.tabs(
    ["Review themes", "Weekly pulse", "Recurring questions", "Canonical explainers",
     "Validation findings"])

# ------------------------------------------------------------------ themes
with tab_themes:
    themes = views.themes_view(storage, run_id)
    if not themes:
        ui.empty_state("No themes for this run.")
    else:
        st.caption(f"{len(themes)} theme(s) (maximum five). Counts come from persisted "
                   "review-to-theme assignments.")
        top = st.columns(3)
        for col, t in zip(top, themes[:3], strict=False):
            with col:
                ui.metric_card(f"#{t['rank']} {t['label']}", t["review_count"],
                               help=f"{t['low_rating_count']} low-rating reviews")
        import altair as alt  # bundled with Streamlit

        chart = alt.Chart(alt.Data(values=[{"Theme": t["label"], "Reviews": t["review_count"]}
                                           for t in themes])).mark_bar(
            color="#00B386", cornerRadiusEnd=4, height=18).encode(
            x=alt.X("Reviews:Q", axis=alt.Axis(tickMinStep=1, grid=True, gridColor="#E2E8F0")),
            y=alt.Y("Theme:N", sort="-x", title=None, axis=alt.Axis(labelLimit=320)),
            tooltip=["Theme:N", "Reviews:Q"]).properties(height=44 * len(themes) + 40)
        st.altair_chart(chart, width="stretch")
        st.dataframe([{"rank": t["rank"], "theme": t["label"], "reviews": t["review_count"],
                       "low ratings": t["low_rating_count"], "method": t["method"],
                       "confusion": t["is_confusion"]} for t in themes],
                     hide_index=True, width="stretch")
        with st.expander("Traceable review references (internal IDs)"):
            for t in themes:
                members = trace["theme_members"].get(t["theme_id"], [])
                st.markdown(f"**{ui.md_escape(t['label'])}** · {len(members)} review(s)")
                st.dataframe(members, hide_index=True, width="stretch")
            if trace["unclassified_review_ids"]:
                st.markdown("**Unclassified**")
                ui.plain_block("\n".join(trace["unclassified_review_ids"]))

# ------------------------------------------------------------------ pulse
with tab_pulse:
    pulse = views.pulse_view(storage, run_id)
    if pulse is None:
        st.warning(f"Pulse not produced (`{run['pulse_incomplete_reason'] or 'not produced'}`).")
    else:
        measured = count_words(pulse["body_markdown"])
        v = st.columns(4)
        with v[0]:
            ui.metric_card("Word count (measured)", f"{measured} / {MAX_WORDS}",
                           help=f"Stored count: {pulse['word_count']}")
        with v[1]:
            ui.metric_card("Verified quotes", f"{len(pulse['quotes'])} / 3")
        with v[2]:
            ui.metric_card("Action proposals", f"{len(pulse['actions'])} / 3")
        with v[3]:
            ui.metric_card("Revision", pulse["revision"])
        ok = measured <= MAX_WORDS and len(pulse["quotes"]) == 3 and len(pulse["actions"]) == 3
        (st.success if ok else st.error)(
            "Structure check: " + ("within 250 words, exactly 3 quotes, exactly 3 actions."
                                   if ok else "the pulse does not meet the required structure."))
        ui.status_badge(pulse["status"])
        st.markdown("**Stakeholder-facing pulse (exact stored text)**")
        ui.plain_block(pulse["body_markdown"])
        st.markdown("**Verified quotes** (verbatim spans of sanitized reviews)")
        for q in pulse["quotes"]:
            with st.container(border=True):
                ui.plain(q["text"])
                st.caption(f"Review `{q['review_id']}` · characters {q['offsets'][0]}–"
                           f"{q['offsets'][1]}")
        st.markdown("**Action proposals** (proposals, not commitments)")
        for a in pulse["actions"]:
            st.markdown(f"{a['position']}. {ui.md_escape(a['text'])}")
            st.caption(f"Evidence reviews: {', '.join(a['evidence_review_ids'])}")
        conf = trace["confusions"]
        st.markdown("**Recurring product or fee confusion**")
        if conf:
            st.dataframe([{"category": c["category"], "topic": c["factual_topic"],
                           "reviews": c["review_count"], "evidence sufficient":
                               c["evidence_sufficient"], "explainer selected":
                               c["selected_for_explainer"]} for c in conf],
                         hide_index=True, width="stretch")
        else:
            st.caption("No recurring confusion detected in this week.")
    with st.expander("Data limitations"):
        st.markdown(
            "- Historical runs describe a past period and are never presented as current.\n"
            "- Themes, quotes and actions come from deterministic agents unless "
            "`WEEKLY_USE_LLM=true` (live LLM behaviour is not validated).\n"
            "- Explainers cite only the registered, reconstructed official corpus; the original "
            "assignment URLs are unavailable.\n"
            "- Trading and withdrawal fee confusions have no registered official source, so "
            "their explainers are blocked.")

# ------------------------------------------------------------------ recurring questions
with tab_questions:
    if qv["status"] != "connected":
        ui.empty_state("No investor-question analysis for this run.",
                       qv.get("note"))
    else:
        if qv["include_synthetic"]:
            st.warning("These counts include SYNTHETIC demonstration questions; they are not "
                       "investor activity.")
        st.markdown(f"IST week **{qv['iso_week']}** · threshold **{qv['threshold']}** "
                    f"occurrences · eligible occurrences **{qv['eligible_occurrences']}** · "
                    f"{qv['triggered_group_count']} group(s) at or above the threshold")
        if not qv["triggered_group_count"]:
            st.markdown(f"No recurring investor question reached {qv['threshold']} "
                        "occurrences this week.")
        for g in qv["groups"]:
            with st.container(border=True):
                a, b = st.columns([4, 2], vertical_alignment="center")
                a.markdown(f"**#{g['rank']} {ui.md_escape(g['label'])}**")
                with b:
                    ui.badge(f"{g['threshold_indicator']} · "
                             + ("reached threshold" if g["triggered"] else "below threshold"),
                             "success" if g["triggered"] else "neutral")
                st.progress(min(g["count"], qv["threshold"]) / qv["threshold"])
                st.caption("Representative question (sanitized):")
                ui.plain(g["representative_question"])
                st.caption(f"Intent {g['normalized_intent']} · method {g['method']} · "
                           f"synthetic occurrences {g['synthetic_count']}")
                with st.expander("Occurrence IDs"):
                    ui.plain_block("\n".join(g["occurrence_ids"]))

# ------------------------------------------------------------------ explainers
with tab_explainers:
    topics = iviews.explainer_topics_view(storage, run_id)
    if not topics:
        ui.empty_state("No explainer topic was attempted for this run.")
    for t in topics:
        with st.container(border=True):
            a, b = st.columns([4, 2], vertical_alignment="center")
            a.markdown(f"**{ui.md_escape(t['topic_key'])}** · origin "
                       f"{ui.md_escape(t['origin'])}")
            with b:
                ui.status_badge(t["outcome"])
            if t["outcome"] != "completed":
                st.error("Blocked: " + (", ".join(t["reason_codes"]) or "no reason recorded"))
                continue
            e = views.explainer_detail(storage, t["explainer_id"], t["explainer_revision"])
            st.markdown(f"**{ui.md_escape(e['title'])}** · revision {e['revision']}")
            ui.status_badge(e["status"])
            for bullet in e["bullets"]:
                st.markdown(f"- {ui.md_escape(bullet)}")
            st.markdown(f"**Official sources ({len(e['sources'])})**")
            for s in e["sources"]:
                ui.citation(s["title"], s["official_url"], revision=s["source_revision"],
                            last_checked=s["last_checked"])
            with st.expander("Claim-level evidence"):
                st.dataframe(e["claims"], hide_index=True, width="stretch")
            if t["origin"] and "question" in str(t["origin"]):
                st.caption("Originated from recurring investor questions"
                           + (" (synthetic demonstration)" if qv.get("include_synthetic")
                              else "") + ".")

# ------------------------------------------------------------------ findings
with tab_findings:
    flags = views.findings_view(storage, run_id)
    ui.findings_table(flags)
    if not flags:
        st.caption("No blocking reviewer findings were recorded for this run.")
storage.close()
