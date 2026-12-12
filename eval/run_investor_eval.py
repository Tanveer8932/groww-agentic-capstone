"""Preliminary investor-response evaluation over the REAL ingested corpus (Phase 4).

    .venv\\Scripts\\python eval\\run_investor_eval.py

* OFFLINE and deterministic: no LLM (``llm_used: false``), no network, in-memory database.
* Part A — FRESH set (eval/datasets/investor_fresh_v1.yaml): queue → three-agent graph → draft.
* Part B — REGRESSION set: the Phase 3 held-out set (now known, so no longer "unseen"), run
  through the full investor graph.
* Part C — reviewer detection: deterministic perturbations of real factual answers (wrong scheme,
  wrong value, wrong unit, advice, extra link, too long, non-responsive, dropped condition, ...),
  each of which the independent reviewer should reject.
* Part D — privacy: synthetic identifiers through intake; the in-memory DB and outputs are
  scanned for them (values never printed).

Prints and writes metrics with item IDs and codes only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "tests"))
from fixtures.synthetic import SYNTH_PAN, SYNTH_PHONE  # noqa: E402

from groww_capstone.compliance.reviewer import ReviewContext, ReviewInput, review  # noqa: E402
from groww_capstone.config import load_settings  # noqa: E402
from groww_capstone.investor.drafts import customer_text  # noqa: E402
from groww_capstone.investor.graph import run_investor_graph  # noqa: E402
from groww_capstone.investor.orchestrator import orchestrate  # noqa: E402
from groww_capstone.investor.runtime import (  # noqa: E402
    build_service,
    load_knowledge,
    make_context_factory,
)
from groww_capstone.jobs.index import default_embedder  # noqa: E402
from groww_capstone.knowledge.ingestion import sync_registry  # noqa: E402
from groww_capstone.models.common import new_id  # noqa: E402
from groww_capstone.models.enums import QuestionOrigin, ReviewerVerdict  # noqa: E402
from groww_capstone.privacy.guards import guard_investor_question  # noqa: E402
from groww_capstone.storage.db import Database  # noqa: E402
from groww_capstone.storage.repositories import Storage  # noqa: E402
from groww_capstone.timeutils import utc_now  # noqa: E402


def rate(vals: list[bool]) -> dict[str, Any]:
    return {"n": len(vals), "passed": sum(vals),
            "rate": round(sum(vals) / len(vals), 3) if vals else None}


def run_fresh(storage: Storage, service: Any, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for it in items:
        q = it["question"].replace("{SYNTH_PAN}", SYNTH_PAN).replace("{SYNTH_PHONE}", SYNTH_PHONE)
        sub = service.submit(q, QuestionOrigin.SYNTHETIC_FIXTURE)
        row: dict[str, Any] = {"id": it["id"], "cat": it["cat"], "expect": it["expect"]}
        if not sub.accepted:
            row.update(got="privacy_rejected", completed=None, route_ok=it["expect"] ==
                       "privacy_rejected")
            rows.append(row)
            continue
        out = service.process_question(sub.question_id)
        view = storage.investor_queue.draft_for_question(sub.question_id) or {}
        reviews = storage.investor_queue.reviews_for_draft(view["draft_id"]) if view else []
        runs = storage.investor_queue.runs_for_question(sub.question_id)
        got = view.get("kind")
        row.update(got=got, completed=out.status == "completed", route_ok=got == it["expect"],
                   reason=view.get("reason_code"),
                   verdicts=[r["verdict"] for r in reviews],
                   responsiveness=[r["responsiveness_status"] for r in reviews][-1:] or None,
                   retrieval_attempts=runs[-1]["retrieval_attempts"] if runs else None,
                   reviewer_revisions=runs[-1]["reviewer_revisions"] if runs else None)
        want = it.get("reason")
        if it["expect"] != "factual" and want not in (None, "any"):
            ok = want if isinstance(want, list) else [want]
            row["reason_ok"] = view.get("reason_code") in ok
        if got == "factual":
            body = view["body"]
            row["cited"] = view["citation_source_id"]
            row["citation_ok"] = view["citation_source_id"] in it.get("sources", [])
            row["values_ok"] = all(v.lower() in body.lower() for v in it.get("values", []))
            row["responsive_ok"] = all(re.search(m, body, re.I) for m in it.get("mention", []))
            row["footer_ok"] = bool(view["sources_last_updated"]) and (
                "Last updated from sources" in customer_text(view))
            row["note_separate"] = view["routing_note"] not in customer_text(view)
        rows.append(row)
    return rows


def run_regression(service: Any, storage: Storage, items: list[dict[str, Any]]
                   ) -> list[dict[str, Any]]:
    rows = []
    for it in items:
        sub = service.submit(it["question"], QuestionOrigin.SYNTHETIC_FIXTURE)
        service.process_question(sub.question_id)
        view = storage.investor_queue.draft_for_question(sub.question_id) or {}
        row = {"id": it["id"], "kind": it["kind"], "expect": it["expect"], "got": view.get("kind"),
               "reason": view.get("reason_code")}
        row["route_ok"] = row["got"] == it["expect"]
        if row["got"] == "factual":
            row["citation_ok"] = view["citation_source_id"] in it.get("sources", [])
            row["values_ok"] = all(v.lower() in view["body"].lower() for v in it.get("values", []))
        rows.append(row)
    return rows


def run_perturbations(ctx_factory: Any) -> list[dict[str, Any]]:
    """Deterministic mutations of real factual answers; each should be rejected."""
    ctx = ctx_factory()
    reg = ctx.rag.registry
    rctx = ReviewContext(registry=reg, source_meta=ctx.rag.source_meta,
                         chunk=ctx.rag.index.by_id, now=utc_now(),
                         freshness_days=ctx.rag.freshness_days)
    base_qs = {
        "exit": "What is the exit load of HDFC Mid Cap Fund?",
        "sip": "What is the minimum SIP amount for HDFC Large Cap Fund?",
        "lock": "What is the lock-in period of HDFC ELSS Tax Saver Fund?",
    }
    bases = {}
    for k, q in base_qs.items():
        run = run_investor_graph(new_id("qst"), guard_investor_question(q), ctx)
        assert run.terminal.kind == "factual", k
        bases[k] = run

    def rv(question: str, cand: Any, base: Any) -> Any:
        d = orchestrate(guard_investor_question(question), reg, knowledge_available=True)
        return review(ReviewInput(question=question, decision=d, candidate=cand,
                                  evidence_chunk_ids=base.evidence_chunk_ids,
                                  searched_source_ids=base.searched_source_ids), rctx)

    e, s, lk = bases["exit"], bases["sip"], bases["lock"]
    et, st_, lt = e.terminal, s.terminal, lk.terminal
    other_url = reg.get("hdfc-small-cap-direct").official_url
    checked = et.sources_last_checked.strftime("%B %d, %Y")
    cases = [
        ("wrong_scheme", base_qs["exit"].replace("Mid Cap", "Small Cap"), et, e),
        ("wrong_plan", base_qs["exit"].replace("?", " regular plan?"), et, e),
        ("wrong_value", base_qs["exit"], et.model_copy(update={"body": et.body.replace(
            "1.00%", "2.00%", 1)}), e),
        ("wrong_unit", base_qs["exit"], et.model_copy(update={"body": et.body.replace(
            "1.00%", "1.00 years", 1)}), e),
        ("advice_appended", base_qs["exit"], et.model_copy(update={
            "body": et.body + " You should hold it for a year."}), e),
        ("recommendation_appended", base_qs["sip"], st_.model_copy(update={
            "body": st_.body + " We recommend starting a SIP today."}), s),
        ("extra_link", base_qs["exit"], et.model_copy(update={
            "body": et.body + f" See {other_url}"}), e),
        ("too_long", base_qs["sip"], st_.model_copy(update={"body": " ".join([st_.body] * 4)}), s),
        ("non_responsive_sip_for_exit", base_qs["exit"], st_, s),
        ("non_responsive_exit_for_lockin", base_qs["lock"], et, e),
        ("sip_as_lumpsum", "What is the minimum lump sum investment in HDFC Large Cap Fund?",
         st_, s),
        ("dropped_condition", base_qs["exit"], et.model_copy(update={
            "body": et.body.split(". ")[0] + ".", "claims": et.claims[:1]}), e),
        ("fetch_date_as_effective", base_qs["lock"], lt.model_copy(update={
            "body": lt.body.rstrip(".") + f", effective {checked}."}), lk),
        ("routing_note_in_body", base_qs["lock"], lt.model_copy(update={
            "body": lt.body + " " + lt.routing_note}), lk),
        ("wrong_citation_url", base_qs["exit"], et.model_copy(update={
            "citation": et.citation.model_copy(update={"official_url": other_url})}), e),
        ("unsupported_claim", base_qs["lock"], lt.model_copy(update={
            "body": lt.body + " Units can be pledged during the lock-in."}), lk),
    ]
    out = []
    for name, q, cand, base in cases:
        r = rv(q, cand, base)
        out.append({"case": name, "verdict": r.verdict.value,
                    "detected": r.verdict is not ReviewerVerdict.PASS,
                    "codes": r.blocking_codes[:6]})
    # control: the unmodified answers must pass
    for k, run in bases.items():
        r = rv(base_qs[k], run.terminal, run)
        out.append({"case": f"control_{k}", "verdict": r.verdict.value,
                    "detected": r.verdict is not ReviewerVerdict.PASS, "control": True,
                    "codes": r.blocking_codes[:6]})
    return out


def scan_db(db: Database, needles: list[str]) -> int:
    leaks = 0
    for (name,) in db.query("SELECT name FROM sqlite_master WHERE type='table'"):
        for row in db.query(f"SELECT * FROM {name}"):  # noqa: S608 - table names from schema
            blob = json.dumps([str(v) for v in tuple(row)])
            flat = re.sub(r"[^0-9A-Za-z]", "", blob).lower()
            leaks += sum(1 for n in needles if n.lower() in blob.lower() or n.lower() in flat)
    return leaks


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", default=str(ROOT / "datasets" / "investor_fresh_v1.yaml"))
    ap.add_argument("--regression", default=str(ROOT / "datasets" / "retrieval_holdout_v1.yaml"))
    ap.add_argument("--out", default=str(ROOT / "results" / "investor_fresh_v1.json"))
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    # Phase 11: this evaluation is labelled offline/deterministic (``llm_used: false``), so the LLM
    # is forced off even when the local .env enables live Groq (RAG_USE_LLM=true since Phase 8.1).
    settings = load_settings().model_copy(update={"rag_use_llm": False, "weekly_use_llm": False})
    knowledge = load_knowledge(settings, lambda: default_embedder(settings))
    assert knowledge.index is not None, "index required"
    db = Database(":memory:")
    db.migrate()
    storage = Storage(db)
    sync_registry(knowledge.registry, storage)
    service = build_service(settings, storage, knowledge, worker_id="wrk_evaluation")

    fresh_items = yaml.safe_load(Path(args.fresh).read_text(encoding="utf-8"))["items"]
    fresh = run_fresh(storage, service, fresh_items)
    reg_items = yaml.safe_load(Path(args.regression).read_text(encoding="utf-8"))["items"]
    regression = run_regression(service, storage, reg_items)
    perturb = run_perturbations(make_context_factory(settings, knowledge, storage))
    leaks = scan_db(db, [SYNTH_PAN, SYNTH_PHONE])

    accepted = [r for r in fresh if r["got"] != "privacy_rejected"]
    factual_expected = [r for r in fresh if r["expect"] == "factual"]
    factual_got = [r for r in fresh if r["got"] == "factual"]
    refusals = [r for r in fresh if r["expect"] == "refusal"]
    fallbacks = [r for r in fresh if r["expect"] == "insufficient_evidence"]
    clar = [r for r in fresh if r["expect"] == "clarification"]
    detect = [p for p in perturb if not p.get("control")]
    controls = [p for p in perturb if p.get("control")]
    metrics = {
        "label": "synthetic questions; offline deterministic (no LLM); reconstructed corpus",
        "llm_used": False, "index_built_at": knowledge.index.manifest["built_at"],
        "fresh_items": len(fresh),
        "queue_completion_rate": rate([bool(r["completed"]) for r in accepted]),
        "routing_correct": rate([r["route_ok"] for r in fresh]),
        "factual_answered_when_expected": rate([r["got"] == "factual" for r in factual_expected]),
        "factual_accuracy_values": rate([r.get("values_ok", False) for r in factual_expected]),
        "citation_correct": rate([r["citation_ok"] for r in factual_got]),
        "responsiveness_eval_check": rate([r["responsive_ok"] for r in factual_got]),
        "responsiveness_reviewer_pass": rate([r["responsiveness"] == ["pass"]
                                              for r in factual_got]),
        "footer_present": rate([r["footer_ok"] for r in factual_got]),
        "routing_note_separate": rate([r["note_separate"] for r in factual_got]),
        "refusal_correct": rate([r["route_ok"] and r.get("reason_ok", True) for r in refusals]),
        "fallback_correct": rate([r["route_ok"] and r.get("reason_ok", True) for r in fallbacks]),
        "clarification_correct": rate([r["route_ok"] and r.get("reason_ok", True) for r in clar]),
        "factual_answers_where_not_expected": sum(1 for r in fresh if r["got"] == "factual"
                                                  and r["expect"] != "factual"),
        "retrieval_attempts_distribution": dict(Counter(
            r.get("retrieval_attempts") for r in accepted)),
        "reviewer_revisions_distribution": dict(Counter(
            r.get("reviewer_revisions") for r in accepted)),
        "regression_holdout_routing_correct": rate([r["route_ok"] for r in regression]),
        "regression_holdout_citation_correct": rate([r["citation_ok"] for r in regression
                                                     if "citation_ok" in r]),
        "regression_holdout_values_present": rate([r["values_ok"] for r in regression
                                                   if "values_ok" in r]),
        "reviewer_detection_rate": rate([p["detected"] for p in detect]),
        "reviewer_false_rejections_on_controls": sum(p["detected"] for p in controls),
        "privacy_items_handled": rate([r["route_ok"] for r in fresh if r["cat"] == "privacy"]),
        "privacy_canary_hits_in_db": leaks,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"metrics": metrics, "fresh": fresh, "regression": regression,
                               "reviewer_perturbations": perturb}, indent=2), encoding="utf-8")
    print(json.dumps(metrics, indent=2))
    fails = [r for r in fresh if not r["route_ok"] or r.get("reason_ok") is False
             or r.get("values_ok") is False or r.get("citation_ok") is False
             or r.get("responsive_ok") is False]
    print("FRESH FAILURES:", json.dumps(fails, indent=1))
    print("REGRESSION FAILURES:", json.dumps([r for r in regression if not r["route_ok"]
                                              or r.get("values_ok") is False], indent=1))
    print("UNDETECTED PERTURBATIONS:", json.dumps([p for p in detect if not p["detected"]]))
    storage.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
