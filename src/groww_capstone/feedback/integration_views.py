"""Safe read models for the Phase 6 bidirectional integration (CLI and Streamlit).

Only opaque IDs, codes, counts, dates, code-owned labels, sanitized representative questions and
official explainer metadata. Never raw input, never personal identifiers.
"""

from __future__ import annotations

import json
from typing import Any

from groww_capstone.feedback.question_frequency import FREQUENCY_THRESHOLD
from groww_capstone.rag.canonical_reuse import ReuseEnvironment, SqliteCanonicalReuse
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import parse_utc


def analysis_view(storage: Storage, analysis_id: str) -> dict[str, Any] | None:
    a = storage.question_frequency.analysis(analysis_id)
    if a is None:
        return None
    groups = storage.question_frequency.groups(analysis_id)
    return {
        "analysis_id": analysis_id, "iso_week": a["iso_week"],
        "data_label": ("SYNTHETIC demonstration questions (not investor activity)"
                       if a["include_synthetic"] else "investor questions (synthetic excluded)"),
        "include_synthetic": bool(a["include_synthetic"]), "threshold": a["threshold"],
        "grouping_version": a["grouping_version"], "embedder": a["embedder"],
        "similarity_threshold": a["similarity_threshold"],
        "eligible_occurrences": a["eligible_occurrence_count"],
        "group_count": a["group_count"], "triggered_group_count": a["triggered_group_count"],
        "groups": [{
            "group_id": g["group_id"], "rank": g["rank"], "label": g["display_label"],
            "representative_question": g["representative_question"],
            "normalized_intent": g["normalized_intent"], "topic": g["topic"],
            "facet": g["facet"], "scheme_id": g["scheme_id"], "plan_type": g["plan_type"],
            "count": g["occurrence_count"], "synthetic_count": g["synthetic_occurrence_count"],
            "triggered": bool(g["triggered"]),
            "threshold_indicator": f"{g['occurrence_count']}/{FREQUENCY_THRESHOLD}",
            "occurrence_ids": g["occurrence_ids"], "method": g["method"],
            "confidence": g["confidence"]} for g in groups],
    }


def run_questions_view(storage: Storage, run_id: str) -> dict[str, Any]:
    run = storage.weekly.get(run_id)
    if run is None:
        return {"status": "unknown_run"}
    if run["question_analysis_id"] is None:
        return {"status": "not_configured", "iso_week": run["iso_week"],
                "note": "This run has no investor-question analysis (e.g. created before Phase 6)."}
    view = analysis_view(storage, run["question_analysis_id"]) or {}
    return {"status": "connected", "run_id": run_id, **view}


def explainer_topics_view(storage: Storage, run_id: str) -> list[dict[str, Any]]:
    return [{"position": t["position"], "outcome": t["outcome"], "topic_key": t["topic_key"],
             "origin": t["origin"], "confusion_id": t["confusion_id"],
             "question_group_ids": t["question_group_ids"], "explainer_id": t["explainer_id"],
             "explainer_revision": t["explainer_revision"],
             "reason_codes": [c for c in (t["reason_codes"] or "").split(",") if c],
             "available_source_ids": t["available_source_ids"]}
            for t in storage.weekly.explainer_topics(run_id)]


def canonical_library(storage: Storage, env: ReuseEnvironment | None, *,
                      allow_fixture_approvals: bool = False) -> list[dict[str, Any]]:
    """Every explainer revision with origin, sources, freshness, approval and reuse eligibility."""
    reuse = SqliteCanonicalReuse(storage.db, allow_fixture_approvals=allow_fixture_approvals)
    out = []
    for e in storage.weekly.list_explainers():
        eid, rev = e["explainer_id"], e["revision"]
        sources = []
        for s in storage.weekly.explainer_sources(eid, rev):
            meta = env.source_meta.get(s["source_id"], {}) if env else {}
            fresh = None
            if env and meta.get("last_checked_at"):
                age = (env.now - parse_utc(meta["last_checked_at"])).days
                fresh = {"age_days": age, "fresh": age <= env.freshness_days,
                         "current_revision": meta.get("revision")}
            sources.append({"source_id": s["source_id"], "title": s["title"],
                            "official_url": s["official_url"],
                            "cited_revision": s["source_revision"],
                            "last_checked": s["last_checked_at"],
                            "verification_status": s["verification_status"], "freshness": fresh})
        history = storage.question_frequency.reuse_history(explainer_id=eid, limit=20)
        out.append({
            "explainer_id": eid, "revision": rev, "topic_key": e["topic_key"],
            "factual_topic": e["factual_topic"], "scheme_id": e["scheme_id"],
            "plan_type": e["plan_type"], "title": e["title"], "status": e["status"],
            "approval": "approved" if e["status"] == "approved" else (
                "pending" if e["status"] in ("in_review", "draft") else e["status"]),
            "origin": e["origin"] or "review_confusion",
            "question_group_ids": json.loads(e["question_group_ids_json"] or "[]"),
            "bullet_count": e["bullet_count"], "sources": sources,
            "reuse_eligibility": (reuse.record_eligibility(eid, rev, env) if env
                                  else "unknown_no_index"),
            "reuse_history": [{"question_id": h["question_id"], "decision": h["decision"],
                               "reason": h["reason_code"], "reviewer_verdict": h["reviewer_verdict"],
                               "fresh_retrievals": h["fresh_retrievals"],
                               "at": h["created_at"]} for h in history],
            "created_at": e["created_at"], "run_id": e["run_id"]})
    return out


def investor_knowledge_path(storage: Storage, question_id: str) -> dict[str, Any]:
    """Knowledge path of one question's draft: canonical reuse or fresh retrieval."""
    draft = storage.investor_queue.draft_for_question(question_id)
    lookups = storage.question_frequency.reuse_history(question_id=question_id)
    accepted = next((x for x in lookups if x["decision"] == "accepted"), None)
    path = ("canonical_reuse" if draft and draft["generation"] == "canonical_reuse"
            else "fresh_retrieval" if draft and draft["generation"] == "rag_agent"
            else "code_owned" if draft else "not_processed")
    return {
        "knowledge_path": path,
        "explainer_id": accepted["explainer_id"] if accepted else None,
        "explainer_revision": accepted["explainer_revision"] if accepted else None,
        "citation_url": draft["citation_url"] if draft else None,
        "fresh_retrieval_attempts": draft["retrieval_attempts"] if draft else None,
        "reviewer_verdict": draft["reviewer_verdict"] if draft else None,
        "canonical_unavailable_reason": (None if path == "canonical_reuse" or not lookups
                                         else lookups[0]["reason_code"]),
        "lookups": [{"decision": x["decision"], "reason": x["reason_code"],
                     "topic_key": x["topic_key"], "fresh_retrievals": x["fresh_retrievals"],
                     "reviewer_verdict": x["reviewer_verdict"]} for x in lookups],
    }
