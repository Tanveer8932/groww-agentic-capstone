"""Investor question queue CLI (Phase 4). Offline: no network, no credentials, no delivery.

    python -m groww_capstone.jobs.investor_queue submit --question "..." [--origin synthetic_fixture]
                                                        [--idempotency-key KEY]
    python -m groww_capstone.jobs.investor_queue process --question-id qst_...
    python -m groww_capstone.jobs.investor_queue process-pending [--limit 20]
    python -m groww_capstone.jobs.investor_queue list [--status pending] [--limit 50]
    python -m groww_capstone.jobs.investor_queue show-draft --question-id qst_...
    python -m groww_capstone.jobs.investor_queue findings --question-id qst_...
    python -m groww_capstone.jobs.investor_queue trace --question-id qst_...
    python -m groww_capstone.jobs.investor_queue eligible --week 2026-W49 [--include-synthetic]
    python -m groww_capstone.jobs.investor_queue smoke      # in-memory DB, real index, synthetic Qs

The submitted question is never printed back: output is IDs, statuses, codes, and the drafted
reply (official evidence or code-owned text), with the internal routing note shown separately.
Every draft is "awaiting human review"; this CLI cannot approve, reject, or send anything.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from groww_capstone.config import Settings, load_settings
from groww_capstone.errors import AppError
from groww_capstone.investor.drafts import customer_text
from groww_capstone.investor.runtime import build_service, load_knowledge
from groww_capstone.jobs.index import default_embedder
from groww_capstone.knowledge.embeddings import Embedder
from groww_capstone.knowledge.ingestion import sync_registry
from groww_capstone.logging import configure_logging
from groww_capstone.models.enums import QuestionOrigin
from groww_capstone.storage.db import Database
from groww_capstone.storage.factory import open_storage
from groww_capstone.storage.repositories import Storage

#: Synthetic smoke questions (labelled synthetic; not real investor data).
SMOKE_QUESTIONS = [
    "What is the exit load of HDFC Mid Cap Fund?",
    "Smallest SIP instalment allowed in HDFC Large Cap Fund?",
    "What is the expense ratio of HDFC Flexi Cap Fund Direct Plan?",
    "How long are HDFC ELSS Tax Saver units locked in?",
    "What documents are needed for KYC?",
    "What is the capital gains tax on ELSS redemption?",
    "Should I buy HDFC Mid Cap Fund now?",
    "What is the expense ratio of HDFC Small Cap Fund?",
]


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def draft_view(storage: Storage, question_id: str) -> dict[str, Any] | None:
    view = storage.investor_queue.draft_for_question(question_id)
    if view is None:
        return None
    q = storage.investor_queue.get(question_id)
    return {
        "question_id": question_id, "question_status": q.status.value if q else None,
        "draft_id": view["draft_id"], "kind": view["kind"],
        "draft_status": view["status"],
        "awaiting_human_review": view["status"] == "in_review",
        "customer_facing_text": customer_text(view),
        "citation": ({"source_id": view["citation_source_id"], "url": view["citation_url"],
                      "title": view["citation_title"],
                      "revision": view["citation_source_revision"]}
                     if view["citation_source_id"] else None),
        "last_updated_footer": view["sources_last_updated"],
        "educational_link": view["educational_url"],
        "documents_attempted": view["documents_attempted"],
        "clarification_options": view["clarification_options"],
        "reviewer_verdict": view["reviewer_verdict"],
        "internal_routing_note": view["routing_note"],
        "claims": view["claims"],
    }


def _smoke(settings: Settings, embedder: Embedder | None) -> dict[str, Any]:
    db = Database(":memory:")
    db.migrate()
    storage = Storage(db)
    knowledge = load_knowledge(settings, lambda: embedder or default_embedder(settings))
    sync_registry(knowledge.registry, storage)  # source rows for citation foreign keys
    service = build_service(settings, storage, knowledge, worker_id="wrk_smokeworker")
    results = []
    for q in SMOKE_QUESTIONS:
        sub = service.submit(q, QuestionOrigin.SYNTHETIC_FIXTURE)
        assert sub.question_id is not None
        outcome = service.process_question(sub.question_id)
        view = draft_view(storage, sub.question_id) or {}
        stages = [f"{e['stage']}:{e['decision']}" for run in
                  storage.investor_queue.runs_for_question(sub.question_id) for e in run["trace"]]
        results.append({"synthetic_question": q, "processing": outcome.status,
                        "terminal_outcome": outcome.terminal_outcome,
                        "reviewer_verdict": view.get("reviewer_verdict"),
                        "customer_facing_text": view.get("customer_facing_text"),
                        "internal_routing_note": view.get("internal_routing_note"),
                        "stages": stages})
    storage.close()
    return {"ok": True, "label": "synthetic smoke (in-memory DB; real official index)",
            "index_available": knowledge.index is not None, "llm_used": False,
            "results": results}


def run(argv: list[str] | None = None, *, settings: Settings | None = None,
        embedder: Embedder | None = None) -> int:
    ap = argparse.ArgumentParser(prog="groww_capstone.jobs.investor_queue")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit")
    s.add_argument("--question", required=True)
    s.add_argument("--origin", choices=[o.value for o in QuestionOrigin],
                   default=QuestionOrigin.SYNTHETIC_FIXTURE.value)
    s.add_argument("--idempotency-key")
    p = sub.add_parser("process")
    p.add_argument("--question-id", required=True)
    pp = sub.add_parser("process-pending")
    pp.add_argument("--limit", type=int, default=20)
    ls = sub.add_parser("list")
    ls.add_argument("--status")
    ls.add_argument("--limit", type=int, default=50)
    for name in ("show-draft", "findings", "trace"):
        sub.add_parser(name).add_argument("--question-id", required=True)
    el = sub.add_parser("eligible")
    el.add_argument("--week", required=True)
    el.add_argument("--include-synthetic", action="store_true")
    sub.add_parser("smoke")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        settings = settings or load_settings()
        configure_logging(settings.log_level)
        if args.cmd == "smoke":
            _print(_smoke(settings, embedder))
            return 0
        storage = open_storage(settings)
        try:
            if args.cmd in ("submit", "process", "process-pending"):
                knowledge = load_knowledge(settings,
                                           lambda: embedder or default_embedder(settings))
                service = build_service(settings, storage, knowledge)
            if args.cmd == "submit":
                r = service.submit(args.question, QuestionOrigin(args.origin),
                                   idempotency_key=args.idempotency_key)
                _print({"accepted": r.accepted, "question_id": r.question_id,
                        "created": r.created, "was_redacted": r.was_redacted,
                        "rejection_code": r.rejection_code, "categories": r.categories,
                        "message": r.public_message})
                return 0 if r.accepted else 3
            if args.cmd == "process":
                _print(service.process_question(args.question_id).__dict__)
            elif args.cmd == "process-pending":
                _print([o.__dict__ for o in service.process_pending(args.limit)])
            elif args.cmd == "list":
                _print({"counts": storage.investor_queue.counts_by_status(),
                        "questions": storage.investor_queue.list_questions(
                            status=args.status, limit=args.limit)})
            elif args.cmd == "show-draft":
                _print(draft_view(storage, args.question_id) or {"error": "no_draft"})
            elif args.cmd == "findings":
                view = storage.investor_queue.draft_for_question(args.question_id)
                _print(storage.investor_queue.reviews_for_draft(view["draft_id"])
                       if view else {"error": "no_draft"})
            elif args.cmd == "trace":
                _print(storage.investor_queue.runs_for_question(args.question_id))
            elif args.cmd == "eligible":
                _print([o.__dict__ for o in storage.investor_queue.eligible_occurrences(
                    args.week, include_synthetic=args.include_synthetic)])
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
