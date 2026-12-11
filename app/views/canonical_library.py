"""Canonical Library — every canonical explainer revision, its official evidence, approval history
and reuse eligibility (Phase 6 read models; eligibility comes from the existing reuse validator).

Read-only. A pending explainer is never shown as reusable: eligibility is the validator's own
answer (``eligible`` only for an approved revision whose binding, hash, sources and claim evidence
all pass). Approval happens only in the Approval Center.
"""

from __future__ import annotations

import streamlit as st

from groww_capstone.feedback import integration_views as iviews
from groww_capstone.feedback import views
from groww_capstone.investor.runtime import reuse_environment
from groww_capstone.ui import components as ui
from groww_capstone.ui import readmodels as rm
from groww_capstone.ui.runtime import knowledge, settings_or_stop, storage_or_stop

ui.page_header("Canonical Library", "Approved explainers from the weekly loop can answer later "
               "investor questions with their original official sources and zero fresh "
               "retrieval. This library shows every revision and why it is, or is not, "
               "reusable.")

settings = settings_or_stop()
kn = knowledge(settings)
storage = storage_or_stop(settings)
env = reuse_environment(settings, kn) if kn.index is not None else None
if env is None:
    st.warning("The official source index is unavailable, so reuse eligibility cannot be "
               "checked (`unknown_no_index`). No explainer is treated as reusable.")

library = iviews.canonical_library(storage, env)
latest: dict[str, int] = {}
for e in library:
    latest[e["explainer_id"]] = max(latest.get(e["explainer_id"], 0), e["revision"])
for e in library:
    e["lifecycle"] = rm.explainer_lifecycle(e, latest[e["explainer_id"]])
    e["fresh_state"] = ("unknown" if not e["sources"] or any(s["freshness"] is None
                                                             for s in e["sources"])
                        else "fresh" if all(s["freshness"]["fresh"] for s in e["sources"])
                        else "stale")

k = st.columns(4)
with k[0]:
    ui.metric_card("Explainer revisions", len(library))
with k[1]:
    ui.metric_card("Pending approval", sum(e["lifecycle"] == "pending" for e in library))
with k[2]:
    ui.metric_card("Approved", sum(e["lifecycle"] in ("approved", "stale") for e in library))
with k[3]:
    ui.metric_card("Reusable now", sum(e["reuse_eligibility"] == "eligible" for e in library))

if not library:
    ui.empty_state("No canonical explainers yet.",
                   "Run a weekly analysis that detects recurring confusion or recurring investor "
                   "questions (Weekly Pulse).")
else:
    def opts(key: str) -> list[str]:
        return sorted({str(e[key] or "—") for e in library})

    r1 = st.columns(4)
    f_topic = r1[0].multiselect("Topic", opts("topic_key"))
    f_scheme = r1[1].multiselect("Scheme", opts("scheme_id"))
    f_plan = r1[2].multiselect("Plan", opts("plan_type"))
    f_state = r1[3].multiselect("Approval state", opts("lifecycle"))
    r2 = st.columns(3)
    f_reuse = r2[0].multiselect("Reuse eligibility", opts("reuse_eligibility"))
    f_fresh = r2[1].multiselect("Freshness", opts("fresh_state"))
    f_origin = r2[2].multiselect("Origin", opts("origin"))
    filters = {"topic_key": f_topic, "scheme_id": f_scheme, "plan_type": f_plan,
               "lifecycle": f_state, "reuse_eligibility": f_reuse, "fresh_state": f_fresh,
               "origin": f_origin}
    shown = [e for e in library
             if all(not v or str(e[k] or "—") in v for k, v in filters.items())]
    st.dataframe([{"explainer": e["explainer_id"], "rev": e["revision"],
                   "topic": e["topic_key"], "scheme": e["scheme_id"], "plan": e["plan_type"],
                   "state": e["lifecycle"], "reuse": e["reuse_eligibility"],
                   "sources": e["fresh_state"], "origin": e["origin"],
                   "reuses": sum(h["decision"] == "accepted" for h in e["reuse_history"])}
                  for e in shown], hide_index=True, width="stretch")
    if not shown:
        ui.empty_state("No explainer matches the filters.")
    else:
        keys = [f"{e['explainer_id']}|{e['revision']}" for e in shown]
        pick = st.selectbox("Explainer detail", keys,
                            format_func=lambda k_: next(
                                f"{e['topic_key']} · r{e['revision']} · {e['lifecycle']}"
                                for e in shown if f"{e['explainer_id']}|{e['revision']}" == k_))
        e = shown[keys.index(pick)]
        d = views.explainer_detail(storage, e["explainer_id"], e["revision"])
        with st.container(border=True):
            a, b, c = st.columns([4, 2, 2], vertical_alignment="center")
            a.markdown(f"### {ui.md_escape(d['title'])}")
            with b:
                ui.status_badge(e["lifecycle"])
            with c:
                ui.badge("Reusable" if e["reuse_eligibility"] == "eligible"
                         else f"Not reusable: {e['reuse_eligibility']}",
                         "success" if e["reuse_eligibility"] == "eligible" else "neutral")
            st.caption(f"`{d['explainer_id']}` · revision {d['revision']} · topic "
                       f"{d['topic_key']} · scheme {d['scheme_id'] or 'general'} · plan "
                       f"{d['plan_type'] or 'n/a'} · origin {e['origin']} · SHA-256 "
                       f"{ui.sha_short(d['content_sha256'])}")
            for bullet in d["bullets"]:
                st.markdown(f"- {ui.md_escape(bullet)}")
            st.markdown(f"**Original official sources ({len(e['sources'])})**")
            for s in e["sources"]:
                fr = s["freshness"] or {}
                cols = st.columns([5, 2], vertical_alignment="center")
                with cols[0]:
                    ui.citation(s["title"], s["official_url"], revision=s["cited_revision"],
                                last_checked=s["last_checked"])
                    st.caption(f"Current indexed revision: {fr.get('current_revision', '—')}")
                with cols[1]:
                    ui.freshness("fresh" if fr.get("fresh") else
                                 "stale" if fr else "never_checked", fr.get("age_days"))
            t1, t2, t3, t4 = st.tabs(["Claim evidence", "Origin", "Approval history",
                                      "Reuse history"])
            with t1:
                st.dataframe(d["claims"], hide_index=True, width="stretch")
            with t2:
                if e["question_group_ids"]:
                    st.markdown("Recurring investor question groups:")
                    ui.plain_block("\n".join(e["question_group_ids"]))
                if d["related_review_ids"]:
                    st.markdown("Originating review confusion (internal review IDs):")
                    ui.plain_block("\n".join(d["related_review_ids"]))
                st.caption(f"Weekly run `{e['run_id']}`")
            with t3:
                hist = rm.approval_history(storage, "canonical_explainer", e["explainer_id"])
                if hist:
                    st.dataframe(hist, hide_index=True, width="stretch")
                else:
                    st.caption("No approval request or decision recorded.")
            with t4:
                if e["reuse_history"]:
                    st.dataframe(e["reuse_history"], hide_index=True, width="stretch")
                    avoided = sum(1 for h in e["reuse_history"]
                                  if h["decision"] == "accepted" and h["fresh_retrievals"] == 0)
                    st.caption(f"Accepted reuses with zero fresh retrieval calls: {avoided}")
                else:
                    st.caption("Not reused yet.")

blocked = rm.blocked_explainer_topics(storage)
if blocked:
    st.subheader("Blocked explainer topics")
    st.caption("Topics the weekly loop attempted but could not ground in two registered "
               "official sources. They are never drafted from unregistered material.")
    st.dataframe(blocked, hide_index=True, width="stretch")
storage.close()
