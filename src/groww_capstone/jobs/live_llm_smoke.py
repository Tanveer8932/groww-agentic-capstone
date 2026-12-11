"""Real-model (Groq) smoke test for BOTH loops — PREPARED, opt-in, never run by default.

Phase 6: one command exercises investor orchestration and drafting, the independent reviewer's
second opinion, and the weekly Theme Clustering (theme discovery) and Weekly Pulse (action
proposals) agents on SYNTHETIC smoke reviews in an in-memory database.

    python -m groww_capstone.jobs.live_llm_smoke                    # readiness check only
    python -m groww_capstone.jobs.live_llm_smoke --confirm-live     # real requests (opt-in)

Required configuration (environment or a local, uncommitted ``.env``):

* ``GROQ_API_KEY`` — your own key (never copied from another project; never printed);
* ``RAG_USE_LLM=true``, ``WEEKLY_USE_LLM=true`` and ``LLM_PROVIDER=groq`` (``LLM_MODEL``
  optional);
* a built index (``python -m groww_capstone.jobs.index build``).

Without ``--confirm-live`` nothing touches the network: the command reports whether live
validation is *ready* or *pending* (and why). With it, the synthetic smoke questions run through
the three-agent graph on an in-memory database with one budgeted client per question; only
verdicts, outcome kinds, and request counts are printed — never prompts, responses, or the key.
Deterministic rules stay authoritative: the model can only propose topics, drafts, and warnings.

Phase 7 report fields (per question and for the weekly run): configured model and the model ID the
provider actually reported, whether the provider was genuinely called (``provider_called``: at
least one request was sent), structured-output acceptance and rejection counts, safe provider
error codes, whether a deterministic fallback produced the result (``fallback_used``), and the
independent reviewer / weekly validation results. A run where every result came from the
deterministic fallback is reported as ``live_model_validated: false`` — a successful fallback is
never a successful live-model test.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from typing import Any

from groww_capstone.config import LlmProvider, load_settings
from groww_capstone.errors import AppError
from groww_capstone.investor.graph import run_investor_graph
from groww_capstone.investor.runtime import load_knowledge, make_context_factory
from groww_capstone.jobs.index import default_embedder
from groww_capstone.jobs.investor_queue import SMOKE_QUESTIONS
from groww_capstone.llm import client_from_settings
from groww_capstone.logging import configure_logging
from groww_capstone.models.common import new_id
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.storage.db import Database
from groww_capstone.storage.repositories import Storage


def readiness() -> dict[str, Any]:
    s = load_settings()
    reasons = []
    if s.groq_api_key is None:
        reasons.append("GROQ_API_KEY is not set")
    if not s.rag_use_llm:
        reasons.append("RAG_USE_LLM is not true")
    if not s.weekly_use_llm:
        reasons.append("WEEKLY_USE_LLM is not true")
    if s.llm_provider is not LlmProvider.GROQ:
        reasons.append("LLM_PROVIDER is not groq")
    return {"live_validation": "ready" if not reasons else "pending",
            "groq_api_key": "set" if s.groq_api_key is not None else "not set",
            "model": s.llm_model, "reasons": reasons}


def usage_report(client: Any, configured_model: str) -> dict[str, Any]:
    """Safe usage summary of one budgeted client (counts and codes only).

    Phase 8.1: ``structured_outputs_rejected`` = provider-side output failures (generation
    failed, truncated, empty) + local validation failures, so it reconciles with the error codes;
    ``operations`` reports each LLM operation independently."""
    if client is None:
        return {"provider_called": False, "requests": 0, "configured_model": configured_model,
                "reported_models": [], "responses_received": 0,
                "structured_outputs_accepted": 0, "structured_outputs_rejected": 0,
                "provider_output_failures": 0, "local_validation_failures": 0,
                "provider_errors": 0, "repair_retries": 0, "budget_exhausted": 0,
                "error_codes": [], "error_code_counts": {}, "operations": {},
                "note": "no client (LLM disabled or no key): deterministic path"}
    u = client.usage
    return {"provider_called": u.requests > 0, "requests": u.requests,
            "configured_model": configured_model, "reported_models": list(u.response_models),
            "responses_received": u.responses_received,
            "structured_outputs_accepted": u.accepted_outputs,
            "structured_outputs_rejected": u.rejected_outputs,
            "provider_output_failures": u.provider_output_failures,
            "local_validation_failures": u.local_validation_failures,
            "provider_errors": u.provider_errors, "error_codes": sorted(set(u.error_codes)),
            "error_code_counts": dict(sorted(Counter(u.error_codes).items())),
            "repair_retries": u.repair_retries, "budget_exhausted": u.budget_exhausted,
            "operations": {k: v.as_dict() for k, v in sorted(u.operations.items())}}


_OP_FIELDS = ("calls", "accepted", "failed_calls", "requests", "responses_received",
              "provider_errors", "provider_output_failures", "local_validation_failures",
              "repair_retries", "budget_exhausted")


def operation_summary(usages: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-operation counts across clients. ``status``: ``live_ok`` (every call
    accepted), ``partial`` (some calls fell back), ``failed`` (no call accepted: every result came
    from the deterministic fallback), ``not_called``."""
    agg: dict[str, dict[str, Any]] = {}
    for usage in usages:
        for name, op in usage.get("operations", {}).items():
            row = agg.setdefault(name, {**{f: 0 for f in _OP_FIELDS}, "error_code_counts": {}})
            for f in _OP_FIELDS:
                row[f] += op[f]
            for code, n in op["error_code_counts"].items():  # counts, not distinct codes
                row["error_code_counts"][code] = row["error_code_counts"].get(code, 0) + n
    for row in agg.values():
        row["status"] = ("not_called" if row["calls"] == 0 else
                         "live_ok" if row["accepted"] == row["calls"] else
                         "failed" if row["accepted"] == 0 else "partial")
    return dict(sorted(agg.items()))


def totals(usages: list[dict[str, Any]]) -> dict[str, int]:
    keys = ("requests", "responses_received", "structured_outputs_accepted",
            "structured_outputs_rejected", "provider_output_failures",
            "local_validation_failures", "provider_errors", "repair_retries", "budget_exhausted")
    return {k: sum(int(u.get(k, 0)) for u in usages) for k in keys}


def _weekly_live(settings: Any) -> dict[str, Any]:
    """Weekly theme discovery and action proposals with the live model (SYNTHETIC reviews,
    in-memory DB). Only codes, counts and generation labels are reported."""
    import tempfile
    from pathlib import Path

    from groww_capstone.feedback.ingestion import import_reviews_csv
    from groww_capstone.feedback.runtime import build_weekly_service
    from groww_capstone.feedback.service import WeeklyRunRequest, weekly_llm_from_settings
    from groww_capstone.jobs.weekly import SMOKE_WEEK, _copy_source_revisions, _write_smoke_csv
    from groww_capstone.knowledge.ingestion import sync_registry
    from groww_capstone.models.enums import DatasetKind

    db = Database(":memory:")
    db.migrate()
    storage = Storage(db)
    service = build_weekly_service(settings, storage, lambda: default_embedder(settings))
    clients: list[Any] = []

    def factory() -> Any:
        c = weekly_llm_from_settings(settings)
        clients.append(c)
        return c

    service.llm_factory = factory
    sync_registry(service.knowledge.registry, storage)
    _copy_source_revisions(settings, storage)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "synthetic_smoke.csv"
        _write_smoke_csv(path)
        import_reviews_csv(path, storage=storage, dataset_kind=DatasetKind.HISTORICAL,
                           source_label="synthetic-smoke")
    out = service.run(WeeklyRunRequest(DatasetKind.HISTORICAL, SMOKE_WEEK, trigger_source="test",
                                       min_reviews=5))
    trace = json.loads(storage.weekly.get(out.run_id)["trace_json"])
    stages = {e["stage"]: e for e in trace}
    run = storage.weekly.get(out.run_id)
    findings = storage.weekly.findings(out.run_id)
    usage = usage_report(clients[-1] if clients else None, settings.llm_model)
    clustering = stages.get("discover_themes", {}).get("decision")
    actions = stages.get("propose_actions", {}).get("decision")
    return {"status": out.status, "llm_requests": out.llm_requests,
            "theme_discovery": clustering,
            "theme_discovery_codes": stages.get("discover_themes", {}).get("codes", []),
            "action_proposals": actions,
            "clustering_method": run["clustering_method"],
            "fallback_used": run["clustering_method"] != "llm_structured"
            or usage["structured_outputs_accepted"] == 0,
            "pulse_outcome": out.pulse_outcome, "explainer_outcome": out.explainer_outcome,
            "independent_validation": {"blocking_failures": sum(
                1 for f in findings if f["severity"] == "blocking" and not f["passed"])},
            "usage": usage}


def run(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="groww_capstone.jobs.live_llm_smoke")
    ap.add_argument("--confirm-live", action="store_true",
                    help="actually send requests to the configured provider")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        status = readiness()
        if not args.confirm_live or status["live_validation"] != "ready":
            status["executed"] = False
            print(json.dumps(status, indent=2))
            return 0
        settings = load_settings()
        configure_logging(settings.log_level)
        knowledge = load_knowledge(settings, lambda: default_embedder(settings))
        db = Database(":memory:")
        db.migrate()
        factory = make_context_factory(settings, knowledge, Storage(db))
        results = []
        for q in SMOKE_QUESTIONS:
            ctx = factory()
            ctx.llm = client_from_settings(settings)
            run_ = run_investor_graph(new_id("qst"), guard_investor_question(q), ctx)
            usage = usage_report(ctx.llm, settings.llm_model)
            results.append({
                "synthetic_question": q, "outcome": run_.terminal.kind,
                "generation": run_.generation,
                "fallback_used": usage["structured_outputs_accepted"] == 0,
                "stages": [{"stage": str(e.stage), "decision": e.decision,
                            "llm_requests": e.llm_requests} for e in run_.trace],
                "independent_review": {"verdicts": [r.verdict.value for r in run_.reviews],
                                       "llm_opinion": run_.final_review.llm_opinion},
                "llm_requests": run_.llm_requests, "llm_hint": run_.decision.llm_topic_hint,
                "usage": usage})
        weekly = _weekly_live(settings)
        usages = [r["usage"] for r in results] + [weekly["usage"]]
        validated = (any(r["usage"]["structured_outputs_accepted"] for r in results)
                     or weekly["usage"]["structured_outputs_accepted"] > 0)
        print(json.dumps({**status, "executed": True, "live_model_validated": validated,
                          "note": "true only if the provider returned at least one accepted "
                                  "structured output; deterministic fallbacks do not count. "
                                  "See operation_summary for per-operation success.",
                          "totals": totals(usages),
                          "operation_summary": operation_summary(usages),
                          "results": results, "weekly": weekly}, indent=2))
        return 0
    except AppError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
