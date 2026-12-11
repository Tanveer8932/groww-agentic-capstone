"""Isolated, reproducible Phase 6 bidirectional demonstration (offline; no credentials).

    python -m groww_capstone.jobs.bidirectional_demo [--week 2026-W38]
           [--out eval/results/phase6_bidirectional_demo_v1.json]

What is real and what is synthetic:

* **Separate evaluation database** — a new SQLite file under ``<RUNTIME_DATA_DIR>/eval/``; the
  runtime database is opened **read-only** only to copy the 73 historical reviews and the official
  source revision metadata. Nothing in the runtime database is changed.
* **Real**: historical Google Play reviews (labelled historical), the registered verified official
  corpus and index, the BGE embedder, the real agents, reviewers and weekly LangGraph.
* **Synthetic (labelled)**: every investor question (``origin = synthetic_fixture``); the weekly runs
  use the labelled demonstration mode. Counts are never investor activity.
* **Isolated approval fixture**: one content approval with approver ``isolated-fixture:…`` bound to
  the exact explainer revision and hash, only inside the evaluation database. It is NOT a human
  approval and production refuses it.

Scenarios: A threshold crossing 4 → 5 → 6 (retry and duplicate do not count), B negative grouping,
C canonical explainer generation from a recurring question, D approved canonical reuse with zero
fresh retrieval, E invalid reuse cases. Results are written once to a new file (never overwritten).
"""

from __future__ import annotations

import argparse
import json

import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from groww_capstone.config import load_settings
from groww_capstone.feedback.question_frequency import FREQUENCY_THRESHOLD
from groww_capstone.feedback.runtime import build_question_service, explainer_knowledge
from groww_capstone.feedback.service import WeeklyFeedbackService, WeeklyRunRequest
from groww_capstone.investor.drafts import customer_text
from groww_capstone.investor.graph import InvestorContext
from groww_capstone.investor.runtime import load_knowledge, reuse_environment
from groww_capstone.investor.service import InvestorQueueService
from groww_capstone.jobs.index import default_embedder
from groww_capstone.models.common import count_sentences, count_words, find_urls, new_id
from groww_capstone.models.enums import DatasetKind, FactTopic, PlanType, QuestionOrigin
from groww_capstone.rag.canonical_reuse import (
    FIXTURE_APPROVER_PREFIX,
    ReuseEnvironment,
    ReuseRequest,
    SqliteCanonicalReuse,
)
from groww_capstone.rag.graph import RagContext
from groww_capstone.storage.db import Database, sqlite_path_from_url
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import isoformat_utc, utc_now

ROOT = Path(__file__).resolve().parents[3]
EXIT_LOAD_PARAPHRASES = [  # the brief's examples (SYNTHETIC questions)
    "What is the exit load of HDFC Mid Cap Fund Direct Plan?",
    "How much is the redemption charge for HDFC Mid Cap Direct?",
    "What fee applies when redeeming HDFC Mid Cap Direct Plan units?",
    "Tell me the exit-load conditions for HDFC Mid Cap Direct.",
    "What are the withdrawal charges applicable to HDFC Mid Cap Fund Direct Plan?",
    "What is the exit load of HDFC Mid Cap Fund Direct Plan?",  # sixth, independent occurrence
]
NEGATIVES = [  # must not inflate the target group (SYNTHETIC)
    "What is the exit load of HDFC Small Cap Fund Direct Plan?",
    "What is the exit load of HDFC Mid Cap Fund Regular Plan?",
    "What is the expense ratio of HDFC Mid Cap Fund Direct Plan?",
    "What is the minimum SIP amount for HDFC Mid Cap Fund Direct Plan?",
    "What is the minimum lump sum investment for HDFC Mid Cap Fund Direct Plan?",
    "What is an exit load?",
    "Should I invest in HDFC Mid Cap Fund Direct Plan?",
    "Is exit load charged when I switch units of HDFC Mid Cap Fund Direct Plan?",
]
KYC_PARAPHRASES = [
    "What documents are required for KYC?",
    "Which documents do I need to submit for KYC?",
    "What proofs are needed to complete mutual fund KYC?",
    "What documents are needed to complete KYC?",
    "Which documents are required to complete my KYC?",
]
REUSE_QUESTION = "What documents must be provided to complete KYC?"
APPROVER = FIXTURE_APPROVER_PREFIX + "phase6-demonstration"
COPY_TABLES = ("sources", "source_revisions", "review_imports", "reviews")


class RetrieverSpy:
    """Counts fresh hybrid retrieval calls (proof of retrieval avoidance)."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.calls = inner, 0

    def retrieve(self, *a: Any, **k: Any) -> Any:
        self.calls += 1
        return self.inner.retrieve(*a, **k)


def _copy_runtime(runtime_path: Path, db: Database) -> dict[str, int]:
    src = sqlite3.connect(f"file:{runtime_path.as_posix()}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    counts = {}
    try:
        with db.transaction() as conn:
            for table in COPY_TABLES:
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
                have = {r[1] for r in src.execute(f"PRAGMA table_info({table})")}
                use = [c for c in cols if c in have]
                rows = src.execute(f"SELECT {','.join(use)} FROM {table}").fetchall()
                values = [tuple(r) for r in rows]
                if table == "sources":  # a source may only be verified once a revision exists
                    vi = use.index("verification_status")
                    values = [(*v[:vi], "unverified", *v[vi + 1:]) for v in values]
                conn.executemany(f"INSERT INTO {table} ({','.join(use)}) VALUES "
                                 f"({','.join('?' for _ in use)})", values)
                counts[table] = len(rows)
            for r in src.execute("SELECT source_id, verification_status FROM sources"):
                conn.execute("UPDATE sources SET verification_status = ? WHERE source_id = ?",
                             (r["verification_status"], r["source_id"]))
    finally:
        src.close()
    return counts


def _approve_fixture(storage: Storage, explainer_id: str, revision: int) -> str:
    row = storage.weekly.explainer(explainer_id, revision)
    assert row is not None
    now = isoformat_utc(utc_now())
    aid = new_id("apr")
    with storage.db.transaction() as conn:
        conn.execute(
            "INSERT INTO approval_records (approval_id, approval_kind, action_type, target_type,"
            " target_id, content_revision, content_sha256, status, approver_id, decided_at,"
            " created_at) VALUES (?, 'content_approval', 'content_review', 'canonical_explainer',"
            " ?, ?, ?, 'approved', ?, ?, ?)",
            (aid, explainer_id, revision, row["content_sha256"], APPROVER, now, now))
        conn.execute("UPDATE canonical_explainers SET status = 'approved', approved_at = ?"
                     " WHERE explainer_id = ? AND revision = ?", (now, explainer_id, revision))
    return aid


def run_demo(week: str, out_path: Path | None) -> dict[str, Any]:
    settings = load_settings()
    runtime_db = sqlite_path_from_url(settings.resolved_database_url)
    assert isinstance(runtime_db, Path) and runtime_db.exists(), "runtime database not found"
    eval_dir = settings.runtime_data_dir / "eval" if settings.runtime_data_dir else (
        runtime_db.parent / "eval")
    eval_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    db_path = eval_dir / f"phase6_demo_{stamp}.db"
    db = Database(db_path)
    db.migrate()
    storage = Storage(db)
    copied = _copy_runtime(runtime_db, db)

    knowledge = load_knowledge(settings, lambda: default_embedder(settings))
    assert knowledge.index is not None and knowledge.retriever is not None
    spy = RetrieverSpy(knowledge.retriever)
    reuse = SqliteCanonicalReuse(db, allow_fixture_approvals=True)  # isolated eval DB only
    # question clock inside the selected historical IST week (Wednesday 10:30 IST)
    year, wk = int(week[:4]), int(week[-2:])
    monday = datetime.fromisocalendar(year, wk, 1).replace(tzinfo=UTC)
    clock = {"t": monday + timedelta(days=2, hours=5)}

    def now() -> datetime:
        return clock["t"]

    def ctx() -> InvestorContext:
        rag = RagContext(registry=knowledge.registry, index=knowledge.index,
                         retriever=spy,  # type: ignore[arg-type]
                         min_score=settings.retrieval_min_score, top_k=settings.retrieval_top_k,
                         max_retries=settings.max_retrieval_retries,
                         freshness_days=settings.source_freshness_days, canonical_reuse=reuse)
        return InvestorContext(rag=rag)

    investor = InvestorQueueService(storage.investor_queue, context_factory=ctx, now=now,
                                    worker_id="wrk_phasesixdemo")
    qsvc = build_question_service(storage, lambda: default_embedder(settings), knowledge)
    weekly = WeeklyFeedbackService(storage, explainer_knowledge(settings, knowledge),
                                   min_reviews=settings.min_reviews_for_pulse,
                                   live_max_age_days=settings.live_data_max_age_days,
                                   questions=qsvc)

    def ask(text: str, key: str | None = None) -> dict[str, Any]:
        clock["t"] += timedelta(minutes=3)
        before = spy.calls
        res = investor.submit(text, QuestionOrigin.SYNTHETIC_FIXTURE, idempotency_key=key)
        if not res.accepted:
            return {"accepted": False, "code": res.rejection_code}
        proc = investor.process_question(res.question_id) if res.created else None
        view = storage.investor_queue.draft_for_question(res.question_id) or {}
        return {"accepted": True, "question_id": res.question_id, "created": res.created,
                "processed": proc.status if proc else "not_reprocessed",
                "kind": view.get("kind"), "generation": view.get("generation"),
                "fresh_retrieval_calls": spy.calls - before}

    def weekly_run() -> dict[str, Any]:
        out = weekly.run(WeeklyRunRequest(DatasetKind.HISTORICAL, week, trigger_source="cli",
                                          include_synthetic_questions=True))
        run = storage.weekly.get(out.run_id)
        p = storage.weekly.pulse(out.run_id)
        sq = json.loads(p["structured_json"])["recurring_investor_questions"] if p else {}
        return {"run_id": out.run_id, "reused": out.reused, "status": out.status,
                "analysis_revision": run["analysis_revision"], "rerun_of": run["rerun_of"],
                "pulse_word_count": p["word_count"] if p else None,
                "pulse_counted_words": count_words(p["body_markdown"]) if p else None,
                "recurring": [{"label": i["label"], "count": i["count"],
                               "group_id": i["group_id"], "occurrence_ids": i["occurrence_ids"]}
                              for i in sq.get("items", [])],
                "findings": [f["code"] for f in storage.weekly.findings(out.run_id)]}

    def exit_count() -> int:
        a = qsvc.analyse(week, True)
        g = [x for x in a.groups if x.partition == ("exit_load", "exit_load", "hdfc-mid-cap",
                                                     "direct") and not x.confidence["qualifiers"]]
        return g[0].count if g else 0

    report: dict[str, Any] = {
        "label": ("ISOLATED DEMONSTRATION — real historical reviews (historical, not current), real "
                  "verified official corpus and BGE index; SYNTHETIC investor questions; isolated "
                  "approval fixture (not a human approval). Offline; no external action."),
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"), "week": week,
        "evaluation_db": db_path.name, "copied_from_runtime_read_only": copied,
        "threshold": FREQUENCY_THRESHOLD,
    }

    # ---------------------------------------------------------------- Scenario A
    a: dict[str, Any] = {"asked": []}
    for q in EXIT_LOAD_PARAPHRASES[:4]:
        a["asked"].append(ask(q))
    a["after_4"] = {"count": exit_count(), "weekly": weekly_run()}
    a["asked"].append(ask(EXIT_LOAD_PARAPHRASES[4]))
    a["after_5"] = {"count": exit_count(), "weekly": weekly_run()}
    sixth = ask(EXIT_LOAD_PARAPHRASES[5], key="demo-sixth-occurrence")
    a["asked"].append(sixth)
    a["after_6"] = {"count": exit_count(), "weekly": weekly_run()}
    a["reprocess_existing"] = investor.process_question(sixth["question_id"]).status
    dup = ask(EXIT_LOAD_PARAPHRASES[5], key="demo-sixth-occurrence")
    a["duplicate_submission"] = {"created": dup["created"],
                                 "same_question": dup["question_id"] == sixth["question_id"]}
    a["after_retry_and_duplicate"] = {"count": exit_count()}
    a["identical_rerun"] = weekly_run()
    report["scenario_a"] = a

    # ---------------------------------------------------------------- Scenario B
    b: dict[str, Any] = {"asked": [ask(q) | {"question": q} for q in NEGATIVES]}
    an = qsvc.analyse(week, True)
    b["target_count_after_negatives"] = exit_count()
    b["groups"] = [{"label": g.display_label, "partition": "|".join(g.partition),
                    "count": g.count, "qualifiers": g.confidence["qualifiers"],
                    "triggered": g.triggered} for g in an.groups]
    b["real_mode_eligible_occurrences"] = len(storage.question_frequency.occurrences(week))
    report["scenario_b"] = b

    # ---------------------------------------------------------------- Scenario C
    c: dict[str, Any] = {"asked": [ask(q) for q in KYC_PARAPHRASES]}
    c["weekly"] = weekly_run()
    run_id = c["weekly"]["run_id"]
    pulse = storage.weekly.pulse(run_id)
    c["pulse_body"] = pulse["body_markdown"] if pulse else None
    c["pulse_quotes"] = len(storage.weekly.quotes(pulse["pulse_id"])) if pulse else 0
    c["pulse_actions"] = len(storage.weekly.actions(pulse["pulse_id"])) if pulse else 0
    c["explainer_topics"] = [{k: t[k] for k in ("position", "outcome", "topic_key", "origin",
                                                  "reason_codes", "explainer_id")}
                             for t in storage.weekly.explainer_topics(run_id)]
    done = [t for t in storage.weekly.explainer_topics(run_id) if t["outcome"] == "completed"]
    explainer = None
    if done:
        eid = done[0]["explainer_id"]
        e = storage.weekly.explainer(eid, 1)
        srcs = storage.weekly.explainer_sources(eid, 1)
        explainer = {"explainer_id": eid, "origin": e["origin"], "status": e["status"],
                     "approved_at": e["approved_at"], "bullet_count": e["bullet_count"],
                     "bullets": json.loads(e["bullets_json"]),
                     "official_citations": len({s["official_url"] for s in srcs}),
                     "sources": [{"source_id": s["source_id"], "url": s["official_url"],
                                  "revision": s["source_revision"],
                                  "last_checked": s["last_checked_at"]} for s in srcs],
                     "claims": len(storage.weekly.explainer_claims(eid, 1)),
                     "question_group_ids": json.loads(e["question_group_ids_json"])}
    c["explainer"] = explainer
    report["scenario_c"] = c

    # ---------------------------------------------------------------- Scenario D
    d: dict[str, Any] = {"before_approval": ask(REUSE_QUESTION)}
    d["before_approval"]["reuse_log"] = storage.question_frequency.reuse_history(
        question_id=d["before_approval"]["question_id"])[0]["reason_code"]
    if explainer is not None:
        d["approval_fixture"] = {"approver": APPROVER,
                                 "approval_id": _approve_fixture(storage,
                                                                 explainer["explainer_id"], 1),
                                 "note": "isolated evaluation fixture, not a human approval"}
        r = ask(REUSE_QUESTION + " ")  # an independent new occurrence
        v = storage.investor_queue.draft_for_question(r["question_id"])
        assert v is not None
        text = customer_text(v)
        log = storage.question_frequency.reuse_history(question_id=r["question_id"])
        q = next(x for x in storage.investor_queue.list_questions(limit=200)
                 if x["question_id"] == r["question_id"])
        d["after_approval"] = {
            **r, "customer_text": text, "visible_official_citations": len(find_urls(text)),
            "citation_url": v["citation_url"], "sentences": count_sentences(v["body"]),
            "retrieval_attempts_recorded": v["retrieval_attempts"],
            "reviewer_verdicts": [x["verdict"] for x in
                                  storage.investor_queue.reviews_for_draft(v["draft_id"])],
            "question_status": q["status"], "draft_status": v["status"],
            "reuse_log": log[0], "routing_note_kept_internal": v["routing_note"] not in text}
    report["scenario_d"] = d

    # ---------------------------------------------------------------- Scenario E
    report["scenario_e"] = _invalid_cases(db, db_path, settings, knowledge, explainer)

    # ---------------------------------------------------------------- totals
    report["external_actions"] = {
        "weekly_runs_external_actions": db.query(
            "SELECT COALESCE(SUM(external_actions),0) n FROM weekly_runs")[0]["n"],
        "execution_ledger_rows": db.query("SELECT COUNT(*) n FROM execution_ledger")[0]["n"],
        "action_authorizations": db.query("SELECT COUNT(*) n FROM approval_records WHERE"
                                          " approval_kind = 'action_authorization'")[0]["n"]}
    report["fresh_retrieval_calls_total"] = spy.calls
    storage.close()
    if out_path is not None:
        if out_path.exists():
            raise SystemExit("refusing to overwrite an existing results file")
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def _invalid_cases(db: Database, db_path: Path, settings: Any, knowledge: Any,
                   explainer: dict[str, Any] | None) -> dict[str, Any]:
    if explainer is None:
        return {"skipped": "no_completed_explainer"}
    eid = explainer["explainer_id"]
    env = reuse_environment(settings, knowledge)
    req = ReuseRequest(REUSE_QUESTION, FactTopic.KYC, "kyc.documents", None, None)
    results: dict[str, Any] = {}

    def on_copy(name: str, sql: list[tuple[str, tuple[Any, ...]]],
                request: ReuseRequest = req, environment: ReuseEnvironment = env,
                allow_fixture: bool = True) -> None:
        copy = db_path.with_name(db_path.stem + f"_{name}.db")
        target = sqlite3.connect(copy)
        with db._lock:  # consistent online copy of the evaluation database
            db._conn.backup(target)
        target.close()
        cdb = Database(copy)
        try:
            for stmt, params in sql:
                cdb.execute(stmt, params)
            res = SqliteCanonicalReuse(cdb, allow_fixture_approvals=allow_fixture).resolve(
                request, environment)
            results[name] = {"decision": res.decision, "reason": res.reason,
                             "reusable": res.accepted}
        finally:
            cdb.close()
            copy.unlink(missing_ok=True)

    now = isoformat_utc(utc_now())
    flip = "UPDATE canonical_explainers SET status = ?, approved_at = NULL WHERE explainer_id = ?"
    on_copy("valid_control", [])
    on_copy("pending", [(flip, ("in_review", eid))])
    on_copy("rejected", [(flip, ("rejected", eid))])
    on_copy("superseded", [(flip, ("superseded", eid))])
    on_copy("expired_approval", [("UPDATE approval_records SET status = 'invalidated',"
                                  " invalidated_at = ?, invalidation_reason = 'expired'"
                                  " WHERE target_id = ?", (now, eid))])
    on_copy("tampered_content", [("DROP TRIGGER trg_explainer_content_immutable", ()),
                                 ("UPDATE canonical_explainers SET bullets_json = ? WHERE"
                                  " explainer_id = ?",
                                  (json.dumps(["Only a selfie is needed to complete KYC."]),
                                   eid))])
    on_copy("fixture_refused_in_production_mode", [], allow_fixture=False)
    meta = dict(env.source_meta)
    sid = explainer["sources"][0]["source_id"]
    newer = {**meta, sid: {**meta[sid], "revision": int(meta[sid]["revision"]) + 1}}
    on_copy("outdated_source_revision", [], environment=ReuseEnvironment(
        env.registry, newer, env.chunk, env.now, env.freshness_days))
    stale = {**meta, sid: {**meta[sid], "last_checked_at": "2025-01-01T00:00:00Z"}}
    on_copy("stale_source", [], environment=ReuseEnvironment(
        env.registry, stale, env.chunk, env.now, env.freshness_days))
    on_copy("wrong_topic", [], request=ReuseRequest("What is NAV?", FactTopic.NAV, "nav", None,
                                                    None))
    on_copy("wrong_scheme", [], request=ReuseRequest(REUSE_QUESTION, FactTopic.KYC,
                                                     "kyc.documents", "hdfc-mid-cap",
                                                     PlanType.DIRECT))
    on_copy("wrong_plan", [("DROP TRIGGER trg_explainer_content_immutable", ()),
                           ("UPDATE canonical_explainers SET topic_key = 'hdfc-mid-cap.kyc',"
                            " scheme_id = 'hdfc-mid-cap', plan_type = 'regular'"
                            " WHERE explainer_id = ?", (eid,))],
            request=ReuseRequest(REUSE_QUESTION, FactTopic.KYC, "kyc.documents",
                                 "hdfc-mid-cap", PlanType.DIRECT))
    on_copy("wrong_facet", [], request=ReuseRequest("What is the minimum SIP?",
                                                    FactTopic.KYC, "minimum_investment.sip",
                                                    None, None))
    on_copy("insufficient_qualifier", [], request=ReuseRequest(
        "What documents are required for KYC for an NRI?", FactTopic.KYC, "kyc.documents",
        None, None))
    on_copy("missing_claim_evidence", [("DELETE FROM explainer_claims WHERE explainer_id = ?"
                                        " AND bullet_index = 0", (eid,))])
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--week", default="2026-W38")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    report = run_demo(args.week, args.out)
    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
