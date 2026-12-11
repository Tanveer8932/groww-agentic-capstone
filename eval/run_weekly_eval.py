"""Phase 5 weekly evaluation on the REAL historical review dataset (offline, deterministic agents).

    .venv\\Scripts\\python eval\\run_weekly_eval.py [--weeks 2026-W35 2026-W38]
                                                   [--out eval/results/weekly_historical_v1.json]

Runs (or reuses, by run identity) the weekly workflow for each ISO week against the runtime
database, then re-verifies every reported number independently from the stored rows: quote
provenance against the stored privacy-safe review text and hash, theme counts against persisted
assignments, citation counts, and that no approval or external execution exists.

Labels: real historical Google Play reviews (historical, not current); official evidence from the
registered reconstructed corpus; offline deterministic clustering — NOT live-model behaviour.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from groww_capstone.config import load_settings
from groww_capstone.feedback import views
from groww_capstone.feedback.runtime import build_weekly_service
from groww_capstone.feedback.service import WeeklyRunRequest
from groww_capstone.jobs.index import default_embedder
from groww_capstone.models.common import sha256_text
from groww_capstone.models.enums import DatasetKind
from groww_capstone.storage.factory import open_storage

ROOT = Path(__file__).resolve().parent


def evaluate_week(storage: Any, service: Any, week: str) -> dict[str, Any]:
    out = service.run(WeeklyRunRequest(DatasetKind.HISTORICAL, week, trigger_source="cli"))
    run = views.run_summary(storage.weekly.get(out.run_id))
    themes = views.themes_view(storage, out.run_id)
    pulse = views.pulse_view(storage, out.run_id)
    trace = views.traceability_view(storage, out.run_id)
    explainer = views.explainer_view(storage, out.run_id)
    findings = views.findings_view(storage, out.run_id)
    quote_checks = []
    for q in (pulse or {}).get("quotes", []):
        r = storage.reviews.get(q["review_id"])
        s, e = q["offsets"]
        quote_checks.append({
            "review_id": q["review_id"],
            "verbatim_substring": r is not None and r.text[s:e] == q["text"],
            "stored_hash_matches": r is not None and sha256_text(r.text.casefold()) == r.text_sha256,
            "quote_eligible": r is not None and r.quote_eligible and not r.was_redacted,
            "primary_member_of_theme": q["review_id"] in {
                m["review_id"] for m in trace["theme_members"].get(q["theme_id"], [])},
        })
    persisted = storage.weekly.persisted_theme_counts(out.run_id)
    exp = explainer.get("explainer")
    selected = next((c for c in trace["confusions"] if c["selected_for_explainer"]), None)
    return {
        "run_id": out.run_id, "reused_existing_run": out.reused,
        "selected_period": run["period_label"], "input_review_count": run["input_review_count"],
        "eligible_review_count": run["eligible_review_count"], "theme_count": len(themes),
        "themes": [{"rank": t["rank"], "label": t["label"], "review_count": t["review_count"],
                    "low_rating_count": t["low_rating_count"]} for t in themes],
        "top_three_counts": [t["review_count"] for t in themes[:3]],
        "unclassified_review_count": len(trace["unclassified_review_ids"]),
        "counts_equal_persisted_assignments": all(a == b for a, b in persisted.values()),
        "quote_count": len(quote_checks), "quote_traceability": quote_checks,
        "action_count": len((pulse or {}).get("actions", [])),
        "actions_traceable": all(a["evidence_review_ids"] for a in (pulse or {}).get("actions", [])),
        "pulse_word_count": (pulse or {}).get("word_count"),
        "recurring_confusions": [{"category": c["category"], "review_count": c["review_count"],
                                  "factual_topic": c["factual_topic"], "kinds": c["kinds"],
                                  "evidence_sufficient": c["evidence_sufficient"]}
                                 for c in trace["confusions"]],
        "explainer_topic": explainer.get("topic_key"),
        "explainer_outcome": explainer.get("outcome"),
        "explainer_reason_codes": explainer.get("reason_codes"),
        "explainer_bullet_count": exp["bullet_count"] if exp else 0,
        "official_citation_count": len(exp["sources"]) if exp else 0,
        "selected_confusion": selected["category"] if selected else None,
        "reviewer_blocking_findings": findings,
        "grounding_validation": "pass" if not findings else "fail",
        "terminal_status": run["status"], "clustering_method": run["clustering_method"],
        "llm_requests": run["llm_requests"],
        "external_actions": {
            "run_external_actions": run["external_actions"],
            "approval_records": storage.db.query("SELECT COUNT(*) n FROM approval_records")[0]["n"],
            "execution_ledger": storage.db.query("SELECT COUNT(*) n FROM execution_ledger")[0]["n"],
        },
        "pulse_body_markdown": (pulse or {}).get("body_markdown"),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--weeks", nargs="+", default=["2026-W35", "2026-W38"])
    ap.add_argument("--out", default=str(ROOT / "results" / "weekly_historical_v1.json"))
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    settings = load_settings()
    storage = open_storage(settings)
    try:
        service = build_weekly_service(settings, storage, lambda: default_embedder(settings))
        results = {w: evaluate_week(storage, service, w) for w in args.weeks}
    finally:
        storage.close()
    report = {
        "label": ("REAL historical Google Play reviews (historical; not current) · official "
                  "evidence from the registered reconstructed corpus · OFFLINE deterministic "
                  "agents (no live LLM) · no external actions"),
        "weeks": results,
    }
    Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    summary = {w: {k: r[k] for k in ("terminal_status", "input_review_count",
                                     "eligible_review_count", "theme_count", "top_three_counts",
                                     "quote_count", "action_count", "pulse_word_count",
                                     "explainer_outcome", "grounding_validation")}
               for w, r in results.items()}
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
