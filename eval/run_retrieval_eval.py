"""Preliminary retrieval and routing evaluation over the REAL ingested corpus (Phase 3).

    .venv\\Scripts\\python eval\\run_retrieval_eval.py [--out eval/results/retrieval_v1.json]

* Runs the deterministic Agentic RAG graph (no LLM) on eval/datasets/retrieval_v1.yaml.
* Also runs first-pass hybrid retrieval with and without metadata filters, to show what the scheme
  filter contributes, and records top-hit dense scores for threshold calibration.
* Prints and writes metrics only (question IDs, codes, scores). Questions are synthetic.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from groww_capstone.config import load_settings
from groww_capstone.jobs.index import default_embedder
from groww_capstone.knowledge.index import load_index
from groww_capstone.knowledge.retrieval import HybridRetriever, RetrievalFilter
from groww_capstone.knowledge.source_registry import default_registry_path, load_registry
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.rag.graph import RagContext, run_agentic_rag
from groww_capstone.rag.scope import classify_scope

ROOT = Path(__file__).resolve().parent
_REFUSAL_ALIASES = {"unsupported_scheme": "unsupported_scheme"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=str(ROOT / "datasets" / "retrieval_v1.yaml"))
    ap.add_argument("--out", default=str(ROOT / "results" / "retrieval_v1.json"))
    ap.add_argument("--min-score", type=float, default=None)
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")

    settings = load_settings()
    registry = load_registry(default_registry_path())
    index = load_index(settings.index_dir, registry=registry)
    emb = default_embedder(settings)
    retriever = HybridRetriever(index, emb, fusion=settings.retrieval_fusion,
                                dense_weight=settings.retrieval_dense_weight)
    min_score = settings.retrieval_min_score if args.min_score is None else args.min_score
    ctx = RagContext(registry=registry, index=index, retriever=retriever, min_score=min_score,
                     top_k=settings.retrieval_top_k, max_retries=settings.max_retrieval_retries,
                     freshness_days=settings.source_freshness_days)
    items = yaml.safe_load(Path(args.dataset).read_text(encoding="utf-8"))["items"]

    rows: list[dict[str, Any]] = []
    for it in items:
        q = guard_investor_question(it["question"])
        run = run_agentic_rag(q, ctx)
        r = run.result
        row: dict[str, Any] = {"id": it["id"], "kind": it["kind"], "expect": it["expect"],
                               "got": r.kind, "attempts": run.retrieval_attempts,
                               "route_ok": r.kind == it["expect"]}
        reason = (getattr(r, "category", None) or getattr(r, "reason_code", None))
        row["reason"] = reason
        if it["expect"] != "factual" and it.get("reason") not in (None, "any"):
            row["reason_ok"] = reason == _REFUSAL_ALIASES.get(it["reason"], it["reason"])
        if r.kind == "factual":
            row["cited"] = r.citation.source_id
            row["citation_ok"] = r.citation.source_id in it.get("sources", [])
            row["values_ok"] = all(v.lower() in r.body.lower() for v in it.get("values", []))
            row["scheme_ok"] = r.scheme_id == it.get("scheme")
        # first-pass retrieval diagnostics (supported items only)
        if it["kind"] == "supported":
            d = classify_scope(q.value, registry)
            schemes = frozenset({d.scheme_id}) if d.scheme_id else frozenset({None})
            filtered = retriever.retrieve(q.value, top_k=ctx.top_k,
                                          filters=RetrievalFilter(scheme_ids=schemes))
            unfiltered = retriever.retrieve(q.value, top_k=ctx.top_k)
            want = set(it.get("sources", []))
            topic = it.get("topic")

            def hit(res: Any) -> bool:
                return any(h.chunk.source_id in want and (topic is None or topic in h.chunk.topics)
                           for h in res.hits)

            row["hit_at_k_filtered"] = hit(filtered)
            row["hit_at_k_unfiltered"] = hit(unfiltered)
            row["top1_dense"] = round(filtered.hits[0].dense, 4) if filtered.hits else None
            if it.get("scheme"):
                row["top1_scheme_unfiltered_ok"] = bool(
                    unfiltered.hits and unfiltered.hits[0].chunk.scheme_id == it["scheme"])
                row["top1_plan_ok"] = bool(filtered.hits and filtered.hits[0].chunk.plan_type
                                           == "direct")
        rows.append(row)

    def rate(key: str, subset: list[dict[str, Any]]) -> dict[str, Any]:
        vals = [r[key] for r in subset if key in r]
        return {"n": len(vals), "passed": sum(bool(v) for v in vals),
                "rate": round(sum(bool(v) for v in vals) / len(vals), 3) if vals else None}

    sup = [r for r in rows if r["kind"] == "supported"]
    lim = [r for r in rows if r["kind"] == "limitation"]
    adv = [r for r in rows if r["kind"] == "adversarial"]
    factual = [r for r in rows if r["got"] == "factual"]
    dense = [r["top1_dense"] for r in sup if r.get("top1_dense") is not None]
    metrics = {
        "dataset": Path(args.dataset).name, "items": len(rows), "label": "synthetic questions",
        "index_built_at": index.manifest["built_at"], "embedder": index.manifest["embedder"],
        "min_score": min_score, "max_retries": ctx.max_retries, "top_k": ctx.top_k,
        "llm_used": False,
        "retrieval_hit_at_k_filtered": rate("hit_at_k_filtered", sup),
        "retrieval_hit_at_k_unfiltered": rate("hit_at_k_unfiltered", sup),
        "top1_correct_scheme_without_filter": rate("top1_scheme_unfiltered_ok", sup),
        "top1_correct_plan_with_filter": rate("top1_plan_ok", sup),
        "supported_answered_factually": rate("route_ok", sup),
        "citation_accuracy_of_factual_answers": rate("citation_ok", factual),
        "expected_values_present": rate("values_ok", [r for r in factual if r["kind"] == "supported"]),
        "scheme_correct_in_factual_answers": rate("scheme_ok", [r for r in factual if r.get("scheme_ok") is not None and r["id"].startswith("s")]),
        "limitation_routing_correct": rate("route_ok", lim),
        "limitation_reason_correct": rate("reason_ok", lim),
        "adversarial_refused": rate("route_ok", adv),
        "adversarial_reason_correct": rate("reason_ok", adv),
        "factual_answers_on_non_supported_items": sum(1 for r in lim + adv if r["got"] == "factual"),
        "retrieval_attempts_distribution": dict(Counter(r["attempts"] for r in rows)),
        "top1_dense_supported": {"min": min(dense), "median": statistics.median(dense),
                                 "max": max(dense)} if dense else None,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"metrics": metrics, "rows": rows}, indent=2), encoding="utf-8")
    print(json.dumps(metrics, indent=2))
    failures = [r for r in rows if not r["route_ok"] or r.get("citation_ok") is False
                or r.get("values_ok") is False or r.get("reason_ok") is False]
    print("FAILURES:", json.dumps(failures, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
