"""Official Sources — the registered official source allowlist and its verification state.

Read-only: opening this page never fetches anything (``jobs.sources ingest`` is the only network
command) and never changes the allowlist. Freshness and coverage come from stored source revisions
and the verified index; nothing is estimated.
"""

from __future__ import annotations

import streamlit as st

from groww_capstone.errors import AppError
from groww_capstone.knowledge.source_registry import default_registry_path, load_registry
from groww_capstone.ui import components as ui
from groww_capstone.ui import readmodels as rm
from groww_capstone.ui.runtime import index_status, settings_or_stop, storage_or_stop

ui.page_header("Official Sources", "Only these registered official pages may be cited. Each "
               "reply cites exactly one of them; each canonical explainer cites exactly two.")

settings = settings_or_stop()
try:
    registry = load_registry(default_registry_path())
except AppError as exc:
    ui.safe_error(exc, "The source registry could not be loaded.")
    st.stop()
storage = storage_or_stop(settings)
chunks, index_error, index = index_status(settings)
rows = rm.source_registry_view(registry, storage, index,
                               freshness_days=settings.source_freshness_days)
storage.close()

disclosure = registry.corpus_disclosure
if not disclosure.lower().startswith("reconstructed official corpus"):
    disclosure = f"Reconstructed official corpus. {disclosure}"
st.info(disclosure)

verified = sum(r["verification_status"] == "verified" for r in rows)
k = st.columns(4)
with k[0]:
    ui.metric_card("Registered sources", len(rows))
with k[1]:
    ui.metric_card("Verified", verified)
with k[2]:
    ui.metric_card("Stale or never checked", sum(r["freshness"] != "fresh" for r in rows))
with k[3]:
    ui.metric_card("Indexed chunks", chunks if chunks is not None else "unavailable")
if index_error:
    st.warning(f"Index unavailable: {index_error}. Chunk counts and topic coverage are not "
               "shown.")
st.caption(f"Freshness policy: a source is fresh for {settings.source_freshness_days} days after "
           "its last successful check. This page does not fetch sources.")

with st.container(border=True):
    st.markdown("**Corpus limitations**")
    for b in registry.blockers:
        st.markdown(f"- **{ui.md_escape(b.blocker_id)}** — {ui.md_escape(b.description)}")
    st.markdown("- **groww.in/pricing** — a *candidate* source for trading and withdrawal "
                "charges. `groww.in` is not an approved host, so it is **not registered** and "
                "those explainers stay blocked.")
    st.markdown("- Only Direct Plan scheme pages are registered; Regular Plan questions receive "
                "a fallback.")

categories = sorted({r["category"] for r in rows})
f1, f2, f3 = st.columns(3)
f_cat = f1.multiselect("Category", categories)
f_ver = f2.multiselect("Verification", sorted({r["verification_status"] for r in rows}))
f_fresh = f3.multiselect("Freshness", sorted({r["freshness"] for r in rows}))
shown = [r for r in rows if (not f_cat or r["category"] in f_cat)
         and (not f_ver or r["verification_status"] in f_ver)
         and (not f_fresh or r["freshness"] in f_fresh)]
st.dataframe(
    [{"source": r["title"], "publisher": r["publisher"], "url": r["official_url"],
      "category": r["category"], "origin": r["corpus_origin"], "scheme": r["scheme_id"],
      "plan": r["plan_type"], "verification": r["verification_status"],
      "fetch": r["fetch_status"], "revision": r["revision"], "last checked (UTC)":
          r["last_checked_at"], "effective date": r["effective_date"],
      "freshness": r["freshness"], "chunks": r["indexed_chunks"]} for r in shown],
    hide_index=True, width="stretch",
    column_config={"url": st.column_config.LinkColumn("official URL")})

if shown:
    pick = st.selectbox("Source detail", range(len(shown)),
                        format_func=lambda i: shown[i]["title"])
    r = shown[pick]
    with st.container(border=True):
        a, b, c = st.columns([4, 2, 2], vertical_alignment="center")
        a.markdown(f"**{ui.md_escape(r['title'])}**")
        with b:
            ui.status_badge(r["verification_status"])
        with c:
            ui.freshness(r["freshness"], r["age_days"])
        ui.citation(r["publisher"], r["official_url"], revision=r["revision"],
                    last_checked=r["last_checked_at"])
        st.caption(f"`{r['source_id']}` · fetch {r['fetch_status']} · extraction "
                   f"{r['extraction_status']} · facts {r['fact_count']} · flags "
                   f"{', '.join(r['flags']) or 'none'}")
        if r["supported_topics"] is not None:
            st.markdown("**Supported factual topics:** "
                        + (", ".join(r["supported_topics"]) or "none"))
            if r["unsupported_topics"]:
                st.markdown("**Not covered by this source:** "
                            + ", ".join(r["unsupported_topics"]))
