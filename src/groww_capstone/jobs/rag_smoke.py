"""Agentic RAG smoke test against the real index (deterministic path; no LLM, no network).

    python -m groww_capstone.jobs.rag_smoke --question "What is the exit load of HDFC Mid Cap Fund?"
    python -m groww_capstone.jobs.rag_smoke --builtin        # a fixed set of synthetic questions

Questions pass the investor-question privacy guard first. Output: result kind, customer-facing
text (official evidence only), and the safe decision trace (stages, codes, IDs, scores).
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from groww_capstone.config import Settings, load_settings
from groww_capstone.errors import AppError, PrivacyViolationError
from groww_capstone.jobs.index import default_embedder
from groww_capstone.knowledge.embeddings import Embedder
from groww_capstone.knowledge.index import load_index
from groww_capstone.knowledge.retrieval import HybridRetriever
from groww_capstone.knowledge.source_registry import default_registry_path, load_registry
from groww_capstone.logging import configure_logging
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.rag.canonical import SqliteCanonicalExplainerLookup
from groww_capstone.rag.graph import RagContext, run_agentic_rag
from groww_capstone.storage.factory import open_storage

#: Synthetic smoke questions (labelled synthetic; not real investor data).
BUILTIN = [
    "What is the exit load of HDFC Mid Cap Fund?",
    "What is the lock-in period of HDFC ELSS Tax Saver Fund?",
    "What is the minimum SIP amount for HDFC Small Cap Fund?",
    "What is the expense ratio of HDFC Flexi Cap Fund Direct Plan?",
    "What documents are needed for KYC?",
    "How is the redemption price of a mutual fund calculated?",
    "Should I buy HDFC Mid Cap Fund now?",
    "What is the exit load of the regular plan of HDFC Large Cap Fund?",
    "What is the expense ratio?",
]


def summarize(question_label: str, run: Any) -> dict[str, Any]:
    r = run.result
    out: dict[str, Any] = {"question": question_label, "kind": r.kind,
                           "retrieval_attempts": run.retrieval_attempts}
    if r.kind == "factual":
        out["customer_text"] = r.customer_text
        out["citation"] = r.citation.model_dump(mode="json")
        out["claims"] = [c.model_dump(mode="json") for c in r.claims]
    elif r.kind in ("refusal", "clarification", "insufficient_evidence"):
        out["message"] = r.message
        link = getattr(r, "educational_link", None)
        out["educational_link"] = link.official_url if link else None
        out["documents_attempted"] = getattr(r, "documents_attempted", None)
    out["routing_note"] = r.routing_note
    out["trace"] = [{k: v for k, v in t.model_dump(mode="json").items() if v not in ([], None)}
                    for t in run.trace]
    return out


def run(argv: list[str] | None = None, *, settings: Settings | None = None,
        embedder: Embedder | None = None) -> int:
    parser = argparse.ArgumentParser(prog="groww_capstone.jobs.rag_smoke")
    parser.add_argument("--question")
    parser.add_argument("--builtin", action="store_true")
    parser.add_argument("--no-trace", action="store_true")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        settings = settings or load_settings()
        configure_logging(settings.log_level)
        registry = load_registry(default_registry_path())
        index = load_index(settings.index_dir, registry=registry)
        emb = embedder or default_embedder(settings)
        retriever = HybridRetriever(index, emb, fusion=settings.retrieval_fusion,
                                    dense_weight=settings.retrieval_dense_weight)
        storage = open_storage(settings)
        ctx = RagContext(registry=registry, index=index, retriever=retriever,
                         min_score=settings.retrieval_min_score, top_k=settings.retrieval_top_k,
                         max_retries=settings.max_retrieval_retries,
                         freshness_days=settings.source_freshness_days,
                         canonical=SqliteCanonicalExplainerLookup(storage.db))
        questions = BUILTIN if args.builtin else [args.question] if args.question else []
        results = []
        for i, q in enumerate(questions):
            try:
                sanitized = guard_investor_question(q)
            except PrivacyViolationError as exc:
                results.append({"question": f"q{i + 1}", "kind": "privacy_rejection",
                                "error": str(exc)})
                continue
            label = q if args.builtin else f"q{i + 1}"
            item = summarize(label, run_agentic_rag(sanitized, ctx))
            if args.no_trace:
                item.pop("trace", None)
            results.append(item)
        storage.close()
        print(json.dumps({"ok": True, "llm_used": False, "results": results}, indent=2,
                         ensure_ascii=False))
        return 0
    except AppError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
