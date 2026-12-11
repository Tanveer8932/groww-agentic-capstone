"""Canonical explainer reuse CLI (Phase 6, direction B). Read-only: never approves anything.

    python -m groww_capstone.jobs.canonical library
    python -m groww_capstone.jobs.canonical eligibility --question "What documents are required for KYC?"
    python -m groww_capstone.jobs.canonical eligibility --explainer-id cex_... [--revision 1]
    python -m groww_capstone.jobs.canonical traces --question-id qst_...
    python -m groww_capstone.jobs.canonical history [--explainer-id cex_...]

``eligibility --question`` classifies the question with the real orchestrator and runs the full
reuse validation (approval binding + content hash + sources + claims + applicability) without
answering it or writing anything. Production refuses isolated test approval fixtures.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from groww_capstone.config import load_settings
from groww_capstone.errors import AppError
from groww_capstone.feedback.integration_views import canonical_library, investor_knowledge_path
from groww_capstone.investor.orchestrator import orchestrate
from groww_capstone.investor.runtime import load_knowledge, reuse_environment
from groww_capstone.jobs.index import default_embedder
from groww_capstone.logging import configure_logging
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.rag.canonical_reuse import ReuseRequest, SqliteCanonicalReuse
from groww_capstone.storage.factory import open_storage


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def run(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("library")
    p = sub.add_parser("eligibility")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--question")
    g.add_argument("--explainer-id")
    p.add_argument("--revision", type=int, default=1)
    sub.add_parser("traces").add_argument("--question-id", required=True)
    sub.add_parser("history").add_argument("--explainer-id")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        storage = open_storage(settings)
        try:
            if args.cmd in ("library", "eligibility"):
                knowledge = load_knowledge(settings, lambda: default_embedder(settings))
                env = reuse_environment(settings, knowledge) if knowledge.index else None
            if args.cmd == "library":
                _print({"production_reuse_note": "Only explainers with a valid content approval "
                        "(Phase 7) can be reused; isolated test fixtures are refused.",
                        "explainers": canonical_library(storage, env)})
            elif args.cmd == "eligibility":
                reuse = SqliteCanonicalReuse(storage.db, allow_fixture_approvals=False)
                if env is None:
                    _print({"error": "index_unavailable"})
                    return 3
                if args.explainer_id:
                    _print({"explainer_id": args.explainer_id, "revision": args.revision,
                            "eligibility": reuse.record_eligibility(args.explainer_id,
                                                                    args.revision, env)})
                else:
                    q = guard_investor_question(args.question)
                    d = orchestrate(q, knowledge.registry, knowledge_available=True)
                    if d.route.value != "rag":
                        _print({"route": d.route.value, "decision": "not_applicable",
                                "reason": "question_not_routed_to_retrieval"})
                        return 0
                    res = reuse.resolve(ReuseRequest(q.value, d.topic, d.facet, d.scheme_id,
                                                     d.plan), env)
                    _print({"topic": d.topic.value, "facet": d.facet, "scheme_id": d.scheme_id,
                            "plan": d.plan.value if d.plan else None, **res.summary(),
                            "would_skip_fresh_retrieval": res.accepted,
                            "candidate_preview": res.candidate.customer_text if res.candidate
                            else None})
            elif args.cmd == "traces":
                path = investor_knowledge_path(storage, args.question_id)
                runs = storage.investor_queue.runs_for_question(args.question_id)
                path["trace_codes"] = [
                    {"attempt": r["attempt"], "stages": [
                        {"stage": e.get("stage"), "decision": e.get("decision"),
                         "codes": e.get("codes", []),
                         "retrieval_attempts": e.get("retrieval_attempts")}
                        for e in r["trace"]]} for r in runs]
                _print(path)
            elif args.cmd == "history":
                _print(storage.question_frequency.reuse_history(explainer_id=args.explainer_id))
        finally:
            storage.close()
        return 0
    except AppError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
