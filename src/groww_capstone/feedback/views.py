"""Safe read models of weekly runs for the CLI and Streamlit (Phase 5).

Output holds opaque internal IDs, codes, counts, dates, the stakeholder-facing pulse body, verified
quotes and official explainer text. Never external review IDs, never full review texts outside the
verified quote spans, never exception messages.
"""

from __future__ import annotations

import json
from typing import Any

from groww_capstone.storage.repositories import Storage


def run_summary(row: Any) -> dict[str, Any]:
    return {
        "run_id": row["run_id"], "status": row["status"], "mode": row["mode"],
        "iso_week": row["iso_week"], "window": [row["window_start"], row["window_end"]],
        "period_label": row["period_label"], "input_review_count": row["review_count"],
        "eligible_review_count": row["eligible_review_count"],
        "insufficient_reason": row["insufficient_reason"],
        "analysis_revision": row["analysis_revision"], "rerun_of": row["rerun_of"],
        "trigger": row["trigger_source"], "clustering_method": row["clustering_method"],
        "pulse_outcome": row["pulse_outcome"],
        "pulse_incomplete_reason": row["pulse_incomplete_reason"],
        "explainer_outcome": row["explainer_outcome"], "error_code": row["error_code"],
        "llm_requests": row["llm_requests"], "external_actions": row["external_actions"],
        "awaiting_human_approval": row["status"] == "awaiting_approval",
        "created_at": row["created_at"], "finished_at": row["finished_at"],
    }


def list_runs(storage: Storage, limit: int = 50) -> list[dict[str, Any]]:
    return [run_summary(r) for r in storage.weekly.list_runs(limit)]


def themes_view(storage: Storage, run_id: str) -> list[dict[str, Any]]:
    return [{"theme_id": t["theme_id"], "rank": t["rank"], "key": t["theme_key"],
             "label": t["label"], "review_count": t["review_count"],
             "low_rating_count": t["low_rating_count"], "method": t["method"],
             "signal_terms": [s for s in (t["signal_terms"] or "").split(",") if s],
             "is_confusion": bool(t["is_confusion"])}
            for t in storage.weekly.themes(run_id)]


def pulse_view(storage: Storage, run_id: str) -> dict[str, Any] | None:
    p = storage.weekly.pulse(run_id)
    if p is None:
        return None
    return {
        "pulse_id": p["pulse_id"], "revision": p["revision"], "status": p["status"],
        "pending_approval": p["status"] == "in_review", "word_count": p["word_count"],
        "content_sha256": p["content_sha256"], "body_markdown": p["body_markdown"],
        "quotes": [{"position": q["position"], "review_id": q["review_id"],
                    "theme_id": q["theme_id"], "text": q["quote_text"],
                    "offsets": [q["start_offset"], q["end_offset"]]}
                   for q in storage.weekly.quotes(p["pulse_id"])],
        "actions": [{"position": a["position"], "theme_id": a["theme_id"],
                     "text": a["idea_text"], "label": "proposal",
                     "evidence_review_ids": json.loads(a["evidence_review_ids_json"])}
                    for a in storage.weekly.actions(p["pulse_id"])],
        "recurring_investor_questions": json.loads(p["structured_json"]).get(
            "recurring_investor_questions"),
    }


def traceability_view(storage: Storage, run_id: str) -> dict[str, Any]:
    themes = {}
    for t in storage.weekly.themes(run_id):
        themes[t["theme_id"]] = [
            {"review_id": m["review_id"], "rating": m["rating"], "review_date": m["review_date"],
             "matched_terms": [s for s in (m["matched_terms"] or "").split(",") if s]}
            for m in storage.weekly.theme_members(t["theme_id"])]
    rows = storage.weekly.run_reviews(run_id)
    return {
        "theme_members": themes,
        "unclassified_review_ids": [r["review_id"] for r in rows if r["unclassified"]],
        "excluded": {r["review_id"]: r["exclusion_reason"] for r in rows if not r["eligible"]},
        "confusions": [{"confusion_id": c["confusion_id"], "category": c["category"],
                        "description": c["description"], "factual_topic": c["factual_topic"],
                        "review_ids": json.loads(c["review_ids_json"]),
                        "review_count": c["review_count"],
                        "theme_ids": json.loads(c["theme_ids_json"]),
                        "kinds": json.loads(c["kinds_json"]),
                        "candidate_source_ids": json.loads(c["candidate_source_ids_json"]),
                        "evidence_sufficient": bool(c["evidence_sufficient"]),
                        "selected_for_explainer": bool(c["selected_for_explainer"])}
                       for c in storage.weekly.confusions(run_id)],
    }


def explainer_view(storage: Storage, run_id: str) -> dict[str, Any]:
    o = storage.weekly.explainer_outcome(run_id)
    if o is None:
        return {"outcome": None}
    out: dict[str, Any] = {"outcome": o["outcome"], "topic_key": o["topic_key"],
                           "confusion_id": o["confusion_id"],
                           "reason_codes": [c for c in (o["reason_codes"] or "").split(",") if c],
                           "available_source_ids": json.loads(o["available_source_ids_json"])}
    if o["outcome"] == "completed":
        out["explainer"] = explainer_detail(storage, o["explainer_id"], o["explainer_revision"])
    return out


def explainer_detail(storage: Storage, explainer_id: str, revision: int) -> dict[str, Any]:
    e = storage.weekly.explainer(explainer_id, revision)
    assert e is not None
    bullets = json.loads(e["bullets_json"])
    return {
        "explainer_id": explainer_id, "revision": revision, "status": e["status"],
        "pending_approval": e["status"] == "in_review", "topic_key": e["topic_key"],
        "factual_topic": e["factual_topic"], "title": e["title"], "summary": e["summary"],
        "scheme_id": e["scheme_id"], "plan_type": e["plan_type"], "bullets": bullets,
        "bullet_count": len(bullets), "content_sha256": e["content_sha256"],
        "created_at": e["created_at"],
        "related_review_ids": json.loads(e["related_review_ids_json"]),
        "sources": [{"position": s["position"], "source_id": s["source_id"],
                     "title": s["title"], "official_url": s["official_url"],
                     "source_revision": s["source_revision"],
                     "last_checked": s["last_checked_at"],
                     "verification_status": s["verification_status"]}
                    for s in storage.weekly.explainer_sources(explainer_id, revision)],
        "claims": [{"bullet_index": c["bullet_index"], "chunk_id": c["chunk_id"],
                    "source_id": c["source_id"], "source_revision": c["source_revision"],
                    "offsets": [c["start_offset"], c["end_offset"]]}
                   for c in storage.weekly.explainer_claims(explainer_id, revision)],
    }


def explainer_library(storage: Storage, *, status: str | None = None,
                      topic_key: str | None = None) -> list[dict[str, Any]]:
    return [{"explainer_id": e["explainer_id"], "revision": e["revision"],
             "topic_key": e["topic_key"], "title": e["title"], "status": e["status"],
             "bullet_count": e["bullet_count"], "run_id": e["run_id"],
             "created_at": e["created_at"]}
            for e in storage.weekly.list_explainers(status=status, topic_key=topic_key)]


def findings_view(storage: Storage, run_id: str) -> list[dict[str, Any]]:
    return [{"artifact": f["artifact"], "revision": f["revision"], "check": f["check_name"],
             "code": f["code"], "severity": f["severity"]}
            for f in storage.weekly.findings(run_id)]


def trace_view(storage: Storage, run_id: str) -> list[dict[str, Any]]:
    row = storage.weekly.get(run_id)
    return json.loads(row["trace_json"]) if row is not None else []
