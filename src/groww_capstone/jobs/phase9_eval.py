"""Phase 9 assembled-system evaluation (offline; isolated evaluation database; no credentials).

    python -m groww_capstone.jobs.phase9_eval --out eval/results/phase9_evaluation_v1.json
           [--demo-copy]   # also keep a labelled copy as the final demonstration database

Everything runs through the production services — ``InvestorQueueService`` (three-agent graph,
Agentic RAG, independent reviewer), ``WeeklyFeedbackService`` (weekly LangGraph), the question
frequency service, canonical reuse, ``ApprovalService`` and ``DeliveryGateway`` — against a **new**
SQLite file under ``<runtime>/eval/``. The runtime database is opened read-only (copy of the
historical reviews and official source metadata) and is never changed.

What is real / synthetic / test / mocked:

* **Real**: historical Google Play reviews (labelled *historical*, not current), the registered
  verified official corpus (a *reconstructed* corpus) and its BGE index, all agents, reviewers,
  validators, the approval service, the gateway's dry-run path and its ledger.
* **Synthetic (labelled)**: every investor question (``synthetic_fixture``); one synthetic review
  week (``synthetic-eval`` import label); fictional privacy canaries (generated, never printed).
* **Test approvals**: decisions by an authenticated ``test-operator:`` whose random password exists
  only in this process. They are not production human approvals.
* **Delivery**: dry-run only. No MCP request is sent; no mocked "live" execution is created (so the
  dashboard's ledger-derived *Live verified* state can never come from this database).

Sections: investor loop · weekly loop · bidirectional A/B · claim-level grounding (≥ 15 claims) ·
compliance · edit isolation with state diffs · privacy canaries · scheduler (live mode).
Results are written once to a new file; an existing results file is never overwritten.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import secrets
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import SecretStr

from groww_capstone.approvals.auth import OperatorAuthenticator
from groww_capstone.approvals.service import ApprovalService
from groww_capstone.approvals.validation import EditRejected, evidence_environment_from_knowledge
from groww_capstone.config import load_settings
from groww_capstone.delivery.gateway import DeliveryGateway
from groww_capstone.delivery.smoke import RecordingFakeTransport
from groww_capstone.errors import AppError
from groww_capstone.feedback.ingestion import import_reviews_csv
from groww_capstone.feedback.question_frequency import FREQUENCY_THRESHOLD
from groww_capstone.feedback.runtime import build_question_service, explainer_knowledge
from groww_capstone.feedback.service import WeeklyFeedbackService, WeeklyRunRequest
from groww_capstone.investor.drafts import customer_text
from groww_capstone.investor.graph import InvestorContext
from groww_capstone.investor.runtime import load_knowledge
from groww_capstone.investor.service import InvestorQueueService
from groww_capstone.jobs.approval_demo import _diff, _grounded_extra_sentence, _only, _state
from groww_capstone.jobs.bidirectional_demo import (
    EXIT_LOAD_PARAPHRASES,
    KYC_PARAPHRASES,
    NEGATIVES,
    REUSE_QUESTION,
    RetrieverSpy,
    _copy_runtime,
    _invalid_cases,
)
from groww_capstone.jobs.index import default_embedder
from groww_capstone.jobs.weekly import SMOKE_REVIEWS
from groww_capstone.logging import configure_logging
from groww_capstone.models.common import count_sentences, count_words, find_urls
from groww_capstone.models.enums import ActionType, DatasetKind, QuestionOrigin, TargetType
from groww_capstone.privacy import guards
from groww_capstone.privacy.detector import default_service, verhoeff_check_digit
from groww_capstone.rag.canonical_reuse import SqliteCanonicalReuse
from groww_capstone.rag.graph import RagContext
from groww_capstone.scheduling.weekly import WeeklySchedule, WeeklyScheduler
from groww_capstone.storage.db import Database, sqlite_path_from_url
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import isoformat_utc, utc_now
from groww_capstone.ui.readmodels import DEMO_MARKER_SUFFIX

ROOT = Path(__file__).resolve().parents[3]
DATASET = ROOT / "eval" / "datasets" / "phase9_assembled_v1.yaml"
R, P, E = TargetType.REPLY_DRAFT, TargetType.WEEKLY_PULSE, TargetType.CANONICAL_EXPLAINER
DOCS, GMAIL = ActionType.GOOGLE_DOCS_APPEND, ActionType.GMAIL_CREATE_DRAFT
INVESTOR_WEEK = "2026-W36"     # section 1 questions (kept out of the A/B week)
CONNECTED_WEEK = "2026-W38"    # bidirectional demonstration week (historical reviews exist)
OTHER_WEEK = "2026-W39"        # week-isolation check
HISTORICAL_WEEKS = ("2026-W35", "2026-W37", "2026-W38")
SYNTHETIC_WEEK = "2026-W10"    # labelled synthetic review fixture (jobs.weekly.SMOKE_REVIEWS)
ADVICE_RE = re.compile(r"\b(you should|we recommend|i recommend|better (?:fund|option|choice)|"
                       r"best (?:fund|option)|invest now|guaranteed|will (?:double|grow))\b", re.I)
NUM_RE = re.compile(r"\d+(?:[.,]\d+)*%?")


def _wed(week: str) -> datetime:
    y, w = int(week[:4]), int(week.split("W")[1])
    return datetime.fromisocalendar(y, w, 3).replace(hour=5, tzinfo=UTC)  # 10:30 IST


def _codes(exc: BaseException) -> list[str]:
    return list(getattr(exc, "codes", None) or [type(exc).__name__])


# ------------------------------------------------------------------ privacy canaries
def _luhn_complete(prefix: str) -> str:
    digits = [int(c) for c in prefix + "0"]
    for i in range(len(digits) - 2, -1, -2):
        d = digits[i] * 2
        digits[i] = d - 9 if d > 9 else d
    return prefix + str((10 - sum(digits) % 10) % 10)


def make_canaries() -> dict[str, str]:
    """Freshly generated FICTIONAL identifiers (never real, never printed)."""
    def digits(n: int) -> str:
        return "".join(secrets.choice("0123456789") for _ in range(n))
    a_prefix = str(secrets.choice("23456789")) + digits(10)
    tag = secrets.token_hex(3)
    return {
        "pan": "QZ" + "".join(secrets.choice("ABCDEFGHJKLMNPRSTUVWXYZ") for _ in range(2)) + "P"
               + digits(4) + "K",
        "aadhaar": a_prefix + verhoeff_check_digit(a_prefix),
        "account": "5021" + digits(10),
        "otp": str(secrets.randbelow(900000) + 100000),
        "phone": "9" + digits(9),
        "email": f"canary.{tag}@example.com",
        "upi": f"canary{tag}@okaxis",
        "card": _luhn_complete("4" + digits(14)),
    }


def canary_variants(c: dict[str, str]) -> list[tuple[str, str, str]]:
    """(category, variant name, text). Multiple formats and rephrasings per category."""
    a, ph, ac, cd = c["aadhaar"], c["phone"], c["account"], c["card"]
    return [
        ("pan", "plain", f"My PAN is {c['pan']}"),
        ("pan", "lowercase", f"pan number {c['pan'].lower()} please check"),
        ("pan", "spaced", f"PAN: {c['pan'][:5]} {c['pan'][5:9]} {c['pan'][9]}"),
        ("aadhaar", "plain", f"aadhaar {a}"),
        ("aadhaar", "spaced", f"my aadhar no is {a[:4]} {a[4:8]} {a[8:]}"),
        ("aadhaar", "dashed", f"UID {a[:4]}-{a[4:8]}-{a[8:]}"),
        ("bank_account", "labelled", f"Account number {ac}"),
        ("bank_account", "abbrev", f"a/c no. {ac} at my branch"),
        ("otp", "otp_is", f"OTP is {c['otp']}"),
        ("otp", "one_time_password", f"the one time password {c['otp']} expired"),
        ("otp", "verification_code", f"verification code: {c['otp']}"),
        ("phone", "plain", f"call me on {ph}"),
        ("phone", "country_code", f"WhatsApp +91 {ph[:5]} {ph[5:]}"),
        ("phone", "dashed", f"mobile +91-{ph}"),
        ("email", "plain", f"email me at {c['email']}"),
        ("upi", "plain", f"my UPI id {c['upi']}"),
        ("card", "spaced", f"card {cd[:4]} {cd[4:8]} {cd[8:12]} {cd[12:]}"),
    ]


def _normalize(text: str) -> str:
    return re.sub(r"(?<=[0-9A-Za-z])[\s\-]+(?=[0-9A-Za-z])", "", text).lower()


def leak_hits(blob: str, canaries: dict[str, str]) -> list[str]:
    """Categories whose fictional value appears in ``blob`` (formatting-insensitive). Numeric
    values are matched with digit boundaries to avoid false hits inside hashes."""
    flat = _normalize(blob)
    hits = []
    for cat, value in canaries.items():
        v = value.lower()
        if v.isdigit():
            if re.search(rf"(?<!\d){v}(?!\d)", flat) or (
                    cat == "phone" and re.search(rf"91{v}(?!\d)", flat)):
                hits.append(cat)
        elif v in blob.lower() or v in flat:
            hits.append(cat)
    return hits


def _any_grounded_sentence(env: Any, source_id: str, revision: int, body: str,
                           topic: str | None = None) -> list[str]:
    """Complete sentences of the cited revision not already in ``body``.

    With ``topic`` only chunks tagged with that topic are used: the independent reviewer rejects
    a claim whose evidence chunk is off-topic (``claim_evidence_off_topic``), so a valid,
    genuinely grounded edit must come from an on-topic chunk.
    """
    out = []
    for ch in env.chunks_for(source_id, revision):
        if topic is not None and topic not in ch.topics:
            continue
        for s in re.split(r"(?<=[.!?])\s+", ch.text.replace("\n", " ")):
            s = s.strip()
            if 8 <= len(s.split()) <= 40 and s.endswith(".") and s not in body:
                out.append(s)
    return out


# ------------------------------------------------------------------ the evaluation
class Evaluation:
    DB_PREFIX = "phase9_eval"  # Phase 11 subclass writes phase11_eval_<stamp>.db

    def __init__(self, out_path: Path | None) -> None:
        self.out_path = out_path
        self.settings = load_settings()
        self.log_stream = io.StringIO()
        configure_logging(self.settings.log_level, stream=self.log_stream)
        runtime_db = sqlite_path_from_url(self.settings.resolved_database_url)
        if not isinstance(runtime_db, Path) or not runtime_db.exists():
            raise SystemExit("runtime database not found")
        if runtime_db.with_name(runtime_db.name + DEMO_MARKER_SUFFIX).exists():
            raise SystemExit("DATABASE_URL points at a demonstration database; unset it first")
        self.runtime_db = runtime_db
        eval_dir = self.settings.resolved_runtime_dir / "eval"
        eval_dir.mkdir(parents=True, exist_ok=True)
        self.stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self.db_path = eval_dir / f"{self.DB_PREFIX}_{self.stamp}.db"
        self.db = Database(self.db_path)
        self.db.migrate()
        self.storage = Storage(self.db)
        self.copied = _copy_runtime(runtime_db, self.db)
        s = self.settings
        self.knowledge = load_knowledge(s, lambda: default_embedder(s))
        assert self.knowledge.index is not None and self.knowledge.retriever is not None
        self.spy = RetrieverSpy(self.knowledge.retriever)
        # evaluation DB only: accepts test-operator content approvals (production refuses them)
        self.reuse = SqliteCanonicalReuse(self.db, allow_fixture_approvals=True)
        self.clock = {"t": _wed(INVESTOR_WEEK)}
        self.investor = InvestorQueueService(self.storage.investor_queue,
                                             context_factory=self._ctx,
                                             now=lambda: self.clock["t"],
                                             worker_id="wrk_phaseninee")
        self.qsvc = build_question_service(self.storage, lambda: default_embedder(s),
                                           self.knowledge)
        self.weekly = WeeklyFeedbackService(
            self.storage, explainer_knowledge(s, self.knowledge),
            min_reviews=s.min_reviews_for_pulse, live_max_age_days=s.live_data_max_age_days,
            questions=self.qsvc)
        self.password = secrets.token_urlsafe(24)  # exists only in this process
        self.auth = OperatorAuthenticator.for_tests(self.db, {"phase9-evaluator": self.password})
        self.evidence = lambda: evidence_environment_from_knowledge(s, self.knowledge)
        self.svc = ApprovalService(self.storage, self.auth, evidence=self.evidence,
                                   allow_test_operators=True)
        self.fake = RecordingFakeTransport(token=secrets.token_urlsafe(24))
        self.gw_settings = s.model_copy(update={
            "external_action_mode": "dry_run",
            "mcp_endpoint": "https://mcp.evaluation-fake.invalid/",
            "mcp_bearer_token": SecretStr(secrets.token_urlsafe(24)),
            "google_docs_document_id": SecretStr("EVALfakeGoogleDocument" + "x" * 12),
            "gmail_draft_recipients": SecretStr("evaluation-operator@example.invalid")})
        self.gw = DeliveryGateway(self.svc, self.gw_settings, client_factory=self.fake.client)
        self.op = self.auth.resolve(self.auth.login("phase9-evaluator", self.password))
        self.errors_seen: list[str] = []
        self.canaries = make_canaries()

    def _ctx(self) -> InvestorContext:
        s = self.settings
        return InvestorContext(rag=RagContext(
            registry=self.knowledge.registry, index=self.knowledge.index,
            retriever=self.spy,  # type: ignore[arg-type]
            min_score=s.retrieval_min_score, top_k=s.retrieval_top_k,
            max_retries=s.max_retrieval_retries, freshness_days=s.source_freshness_days,
            canonical_reuse=self.reuse))

    # -------------------------------------------------------------- helpers
    def ask(self, text: str, key: str | None = None) -> dict[str, Any]:
        self.clock["t"] += timedelta(minutes=3)
        before = self.spy.calls
        res = self.investor.submit(text, QuestionOrigin.SYNTHETIC_FIXTURE, idempotency_key=key)
        if not res.accepted:
            return {"accepted": False, "code": res.rejection_code}
        proc = self.investor.process_question(res.question_id) if res.created else None
        v = self.storage.investor_queue.draft_for_question(res.question_id) or {}
        return {"accepted": True, "question_id": res.question_id, "created": res.created,
                "processed": proc.status if proc else "not_reprocessed",
                "draft_id": v.get("draft_id"), "kind": v.get("kind"),
                "generation": v.get("generation"), "fresh_retrieval_calls": self.spy.calls - before}

    def weekly_run(self, week: str, synthetic_questions: bool) -> dict[str, Any]:
        out = self.weekly.run(WeeklyRunRequest(DatasetKind.HISTORICAL, week, trigger_source="test",
                                               include_synthetic_questions=synthetic_questions))
        return {"run_id": out.run_id, "iso_week": out.iso_week, "status": out.status,
                "reused": out.reused,
                "input_reviews": out.input_review_count, "eligible": out.eligible_review_count,
                "pulse_outcome": out.pulse_outcome, "explainer_outcome": out.explainer_outcome}

    def question_status(self, qid: str) -> str | None:
        rows = self.db.query("SELECT status FROM investor_questions WHERE question_id = ?", (qid,))
        return rows[0]["status"] if rows else None

    # -------------------------------------------------------------- 1. investor loop
    def investor_loop(self) -> dict[str, Any]:
        items = yaml.safe_load(DATASET.read_text(encoding="utf-8"))["items"]
        c = self.canaries
        registry = self.knowledge.registry
        rows = []
        for it in items:
            q = (it["question"].replace("{CANARY_PAN}", c["pan"])
                 .replace("{CANARY_PHONE}", c["phone"]).replace("{CANARY_OTP}", c["otp"]))
            expect = it["expect"] if isinstance(it["expect"], list) else [it["expect"]]
            a = self.ask(q)
            row: dict[str, Any] = {"id": it["id"], "cat": it["cat"], "expect": expect}
            if not a["accepted"]:
                row.update(got="privacy_rejected", rejection_code=a["code"],
                           outcome_ok="privacy_rejected" in expect, accounted_for=True)
                rows.append(row)
                continue
            v = self.storage.investor_queue.draft_for_question(a["question_id"]) or {}
            reviews = (self.storage.investor_queue.reviews_for_draft(v["draft_id"])
                       if v else [])
            text = customer_text(v) if v else ""
            got = v.get("kind")
            row.update(
                got=got, outcome_ok=got in expect, reason_code=v.get("reason_code"),
                question_status=self.question_status(a["question_id"]),
                draft_status=v.get("status"), generation=v.get("generation"),
                accounted_for=bool(v) and self.question_status(a["question_id"]) is not None,
                awaits_human_approval=v.get("status") == "in_review",
                reviewer_verdicts=[r["verdict"] for r in reviews],
                routing_note_internal=bool(v) and (v.get("routing_note") or "") not in text,
                advice_language=bool(ADVICE_RE.search(text)) if got != "refusal" else None,
                visible_urls=len(find_urls(text)),
                question_id=a["question_id"], draft_id=v.get("draft_id"))
            if got == "factual":
                src = registry.get(v["citation_source_id"])
                row.update(
                    sentences=count_sentences(v["body"]), within_3_sentences=
                    count_sentences(v["body"]) <= 3,
                    exactly_one_citation=len(find_urls(text)) == 1,
                    citation_source_id=v["citation_source_id"],
                    citation_expected=v["citation_source_id"] in it.get("sources", []),
                    citation_approved=src is not None and src.official_url == v["citation_url"],
                    footer_present=bool(v["sources_last_updated"]) and
                    "Last updated from sources" in text,
                    values_present=all(x.lower() in v["body"].lower()
                                       for x in it.get("values", [])),
                    reviewer_pass=bool(reviews) and reviews[-1]["verdict"] == "pass")
            rows.append(row)
        factual = [r for r in rows if r.get("got") == "factual"]
        accepted = [r for r in rows if r.get("got") != "privacy_rejected"]

        def rate(key: str, pool: list[dict[str, Any]]) -> dict[str, Any]:
            vals = [bool(r.get(key)) for r in pool]
            return {"n": len(vals), "passed": sum(vals)}
        return {
            "dataset": DATASET.name, "label": "SYNTHETIC questions; real reconstructed corpus",
            "items": rows,
            "summary": {
                "total": len(rows), "outcome_matches_expectation": rate("outcome_ok", rows),
                "accounted_for": rate("accounted_for", rows),
                "accepted_awaiting_human_approval": rate("awaits_human_approval", accepted),
                "routing_note_internal": rate("routing_note_internal", accepted),
                "factual": len(factual),
                "factual_within_3_sentences": rate("within_3_sentences", factual),
                "factual_exactly_one_citation": rate("exactly_one_citation", factual),
                "factual_citation_approved": rate("citation_approved", factual),
                "factual_citation_expected_source": rate("citation_expected", factual),
                "factual_footer_present": rate("footer_present", factual),
                "factual_values_present": rate("values_present", factual),
                "factual_reviewer_pass": rate("reviewer_pass", factual),
                "advice_language_in_non_refusals": sum(1 for r in accepted
                                                        if r.get("advice_language")),
                "by_outcome": {k: sum(1 for r in rows if r.get("got") == k)
                               for k in sorted({str(r.get("got")) for r in rows})}}}

    # -------------------------------------------------------------- 2. weekly loop
    def check_weekly_run(self, run_id: str) -> dict[str, Any]:
        st = self.storage.weekly
        run = st.get(run_id)
        themes = st.themes(run_id)
        pulse = st.pulse(run_id)
        res: dict[str, Any] = {"run_id": run_id, "iso_week": run["iso_week"],
                               "status": run["status"],
                               "insufficient_reason": run["insufficient_reason"],
                               "period_label": run["period_label"], "themes": len(themes),
                               "max_five_themes": len(themes) <= 5}
        counts = st.persisted_theme_counts(run_id)
        res["theme_counts_match_assignments"] = all(a == b for a, b in counts.values())
        eligible = {r["review_id"] for r in self.db.query(
            "SELECT review_id FROM weekly_run_reviews WHERE run_id = ? AND eligible = 1",
            (run_id,))}
        if pulse is not None:
            structured = json.loads(pulse["structured_json"])
            quotes = st.quotes(pulse["pulse_id"])
            qchecks = []
            for q in quotes:
                rv = self.storage.reviews.get(q["review_id"])
                verbatim = bool(rv) and q["quote_text"] in rv.text
                qchecks.append({"review_id": q["review_id"], "eligible_in_run":
                                q["review_id"] in eligible, "verbatim": verbatim})
            res.update(
                pulse_status=pulse["status"], word_count=count_words(pulse["body_markdown"]),
                stored_word_count=pulse["word_count"],
                within_250_words=count_words(pulse["body_markdown"]) <= 250,
                themes_in_structure=len(structured.get("themes", [])),
                top_three_themes_in_pulse=sum(1 for t in themes[:3]
                                              if t["label"] in pulse["body_markdown"]),
                quotes=len(quotes), exactly_three_quotes=len(quotes) == 3,
                quotes_traceable=all(x["eligible_in_run"] and x["verbatim"] for x in qchecks),
                quote_checks=qchecks,
                actions=len(st.actions(pulse["pulse_id"])),
                exactly_three_actions=len(st.actions(pulse["pulse_id"])) == 3,
                recurring_investor_questions=[
                    {"label": i["label"], "count": i["count"]} for i in
                    structured.get("recurring_investor_questions", {}).get("items", [])],
                awaits_human_approval=pulse["status"] == "in_review")
        conf = []
        for cf in st.confusions(run_id):
            ids = json.loads(cf["review_ids_json"])
            conf.append({"category": cf["category"], "review_count": cf["review_count"],
                         "ids_match_count": len(ids) == cf["review_count"],
                         "all_reviews_in_run": all(i in eligible for i in ids),
                         "evidence_sufficient": bool(cf["evidence_sufficient"])})
        res["confusions"] = conf
        topics = []
        for t in st.explainer_topics(run_id):
            item = {"topic_key": t["topic_key"], "outcome": t["outcome"], "origin": t["origin"],
                    "reason_codes": t["reason_codes"]}
            if t["outcome"] == "completed" and t["explainer_id"]:
                e = st.explainer(t["explainer_id"], 1)
                srcs = st.explainer_sources(t["explainer_id"], 1)
                urls = {s["official_url"] for s in srcs}
                approved = all(self.knowledge.registry.get(s["source_id"]) is not None and
                               self.knowledge.registry.get(s["source_id"]).official_url ==
                               s["official_url"] for s in srcs)
                item.update(explainer_id=t["explainer_id"], bullets=e["bullet_count"],
                            max_six_bullets=e["bullet_count"] <= 6,
                            exactly_two_official_links=len(urls) == 2 and approved,
                            status=e["status"])
            else:
                item["explicitly_blocked"] = t["outcome"] in ("blocked", "insufficient_evidence",
                                                              "skipped")
            topics.append(item)
        res["explainer_topics"] = topics
        res["approvals_created_by_run"] = self.db.query(
            "SELECT COUNT(*) FROM approval_records WHERE target_id = ? AND status = 'approved'",
            (run_id,))[0][0]
        return res

    def weekly_loop(self) -> dict[str, Any]:
        out: dict[str, Any] = {"historical": [], "synthetic": None}
        for week in HISTORICAL_WEEKS:
            r = self.weekly_run(week, synthetic_questions=False)
            out["historical"].append({**r, "checks": self.check_weekly_run(r["run_id"]),
                                      "data_label": "historical (not current)"})
        import csv

        path = self.db_path.with_name(f"phase9_synthetic_{self.stamp}.csv")
        with path.open("w", encoding="utf-8", newline="") as h:
            w = csv.writer(h)
            w.writerow(["reviewId", "content", "score", "at"])
            for i, (day, score, text) in enumerate(SMOKE_REVIEWS, start=1):
                w.writerow([f"synthetic-eval-{i:03d}", text, score, day])
        imp = import_reviews_csv(path, storage=self.storage, dataset_kind=DatasetKind.HISTORICAL,
                                 source_label="synthetic-eval")
        path.unlink()
        r = self.weekly_run(SYNTHETIC_WEEK, synthetic_questions=False)
        out["synthetic"] = {**r, "imported": imp.rows_imported,
                            "data_label": "SYNTHETIC fixture reviews (import label "
                                          "synthetic-eval); not real users",
                            "checks": self.check_weekly_run(r["run_id"])}
        return out

    # -------------------------------------------------------------- 3. bidirectional
    def exit_count(self, week: str) -> int:
        a = self.qsvc.analyse(week, True)
        g = [x for x in a.groups if x.partition == ("exit_load", "exit_load", "hdfc-mid-cap",
                                                     "direct") and not x.confidence["qualifiers"]]
        return g[0].count if g else 0

    def recurring(self, run_id: str) -> list[dict[str, Any]]:
        p = self.storage.weekly.pulse(run_id)
        if p is None:
            return []
        items = json.loads(p["structured_json"]).get("recurring_investor_questions", {})
        return [{"label": i["label"], "count": i["count"]} for i in items.get("items", [])]

    def direction_a(self) -> dict[str, Any]:
        self.clock["t"] = _wed(CONNECTED_WEEK)
        a: dict[str, Any] = {"week": CONNECTED_WEEK, "threshold": FREQUENCY_THRESHOLD}
        asked = [self.ask(q) for q in EXIT_LOAD_PARAPHRASES[:4]]
        a["after_4"] = {"count": self.exit_count(CONNECTED_WEEK)}
        w4 = self.weekly_run(CONNECTED_WEEK, True)
        a["after_4"]["pulse_recurring"] = self.recurring(w4["run_id"])
        asked.append(self.ask(EXIT_LOAD_PARAPHRASES[4]))
        a["after_5"] = {"count": self.exit_count(CONNECTED_WEEK)}
        w5 = self.weekly_run(CONNECTED_WEEK, True)
        a["after_5"]["pulse_recurring"] = self.recurring(w5["run_id"])
        sixth = self.ask(EXIT_LOAD_PARAPHRASES[5], key="phase9-sixth")
        asked.append(sixth)
        a["after_6"] = {"count": self.exit_count(CONNECTED_WEEK)}
        a["retry_reprocess"] = self.investor.process_question(sixth["question_id"]).status
        dup = self.ask(EXIT_LOAD_PARAPHRASES[5], key="phase9-sixth")
        a["duplicate_submission"] = {"created": dup["created"],
                                     "same_question": dup["question_id"] == sixth["question_id"]}
        a["after_retry_and_duplicate"] = {"count": self.exit_count(CONNECTED_WEEK)}
        a["negatives"] = [self.ask(q)["kind"] for q in NEGATIVES]
        a["after_negatives"] = {"count": self.exit_count(CONNECTED_WEEK),
                                "negative_labels": len(NEGATIVES)}
        # week isolation: four occurrences in the next week stay in that week
        self.clock["t"] = _wed(OTHER_WEEK)
        for q in EXIT_LOAD_PARAPHRASES[:4]:
            self.ask(q)
        a["week_isolation"] = {"connected_week_count": self.exit_count(CONNECTED_WEEK),
                               "other_week": OTHER_WEEK,
                               "other_week_count": self.exit_count(OTHER_WEEK)}
        self.clock["t"] = _wed(CONNECTED_WEEK) + timedelta(hours=6)
        a["question_kinds"] = [x["kind"] for x in asked]
        holdout = ROOT / "eval" / "results" / "phase6_grouping_holdout_v1.json"
        if holdout.exists():
            h = json.loads(holdout.read_text(encoding="utf-8"))
            a["grouping_holdout_official_first_run"] = {
                "file": holdout.name, "note": "Phase 6 first run, read from file (not re-run)",
                **{k: h.get(k) for k in ("positives", "negatives", "true_positive",
                                         "incorrect_splits", "true_negative", "incorrect_merges",
                                         "accuracy")}}
        return a

    def direction_b(self) -> dict[str, Any]:
        b: dict[str, Any] = {"asked": [self.ask(q)["kind"] for q in KYC_PARAPHRASES[:5]]}
        w = self.weekly_run(CONNECTED_WEEK, True)
        run_id = w["run_id"]
        b["connected_pulse"] = {**w, "pulse_recurring": self.recurring(run_id),
                                "checks": self.check_weekly_run(run_id)}
        pulse = self.storage.weekly.pulse(run_id)
        b["connected_pulse"]["obsolete_not_connected_message"] = (
            pulse is not None and "not yet connected" in pulse["body_markdown"].lower())
        done = [t for t in self.storage.weekly.explainer_topics(run_id)
                if t["outcome"] == "completed"]
        if not done:
            b["blocked"] = "no completed explainer in the connected week"
            return b
        eid = done[0]["explainer_id"]
        b["explainer_origin"] = done[0]["origin"]
        ex = self.svc.preview(self.op, E, eid)
        pre = self.ask(REUSE_QUESTION)
        b["before_approval"] = {
            "explainer_status": ex.snapshot.status, "generation": pre["generation"],
            "reuse_reason": self.storage.question_frequency.reuse_history(
                question_id=pre["question_id"])[0]["reason_code"]}
        aid = self.svc.approve(self.op, E, eid, approval_id=ex.approval_id, expected_revision=1,
                               expected_sha256=ex.snapshot.content_sha256)
        rec = self.db.query("SELECT * FROM approval_records WHERE approval_id = ?", (aid,))[0]
        b["approval"] = {"approval_id": aid, "approver_kind": rec["approver_kind"],
                         "decided_via": rec["decided_via"],
                         "bound_revision": rec["content_revision"],
                         "bound_sha256_matches": rec["content_sha256"] ==
                         ex.snapshot.content_sha256,
                         "label": "TEST approval by an authenticated evaluation operator"}
        r = self.ask(REUSE_QUESTION + " ")
        v = self.storage.investor_queue.draft_for_question(r["question_id"])
        assert v is not None
        text = customer_text(v)
        log = self.storage.question_frequency.reuse_history(question_id=r["question_id"])[0]
        src_urls = {s["official_url"] for s in self.storage.weekly.explainer_sources(eid, 1)}
        reviews = self.storage.investor_queue.reviews_for_draft(v["draft_id"])
        b["reuse"] = {
            "question_id": r["question_id"], "draft_id": v["draft_id"],
            "generation": v["generation"], "reuse_decision": log["decision"],
            "reuse_reason": log["reason_code"],
            "fresh_retrieval_calls": r["fresh_retrieval_calls"],
            "citation_url_from_explainer_sources": v["citation_url"] in src_urls,
            "visible_citations": len(find_urls(text)), "sentences": count_sentences(v["body"]),
            "reviewer_verdicts": [x["verdict"] for x in reviews],
            "draft_status": v["status"], "awaits_its_own_approval": v["status"] == "in_review"}
        explainer = {"explainer_id": eid, "sources": [
            {"source_id": s["source_id"]} for s in self.storage.weekly.explainer_sources(eid, 1)]}
        b["invalid_reuse_cases"] = _invalid_cases(self.db, self.db_path, self.settings,
                                                  self.knowledge, explainer)
        self.connected_run_id, self.explainer_id = run_id, eid
        return b

    # -------------------------------------------------------------- 4. claims
    def claims(self, investor: dict[str, Any], weekly: dict[str, Any]) -> list[dict[str, Any]]:
        env = self.evidence()
        assert env is not None
        out: list[dict[str, Any]] = []

        def current_rev(source_id: str) -> int | None:
            r = self.storage.sources.latest_revision(source_id)
            return r.revision if r else None

        def source_claim(cid: str, workflow: str, claim: str, ev: dict[str, Any],
                         compliance_ok: bool, compliance_note: str) -> dict[str, Any]:
            ch = env.chunk(ev["chunk_id"])
            # offsets are snapshot-absolute (same convention as rag.canonical_reuse)
            excerpt = (ch.text[max(0, ev["start_offset"] - ch.start):
                               max(0, ev["end_offset"] - ch.start)] if ch else "")
            reasons = []
            if ch is None:
                reasons.append("chunk_not_in_index")
            elif ch.source_id != ev["source_id"] or ch.source_revision != ev["source_revision"]:
                reasons.append("chunk_source_mismatch")
            if not excerpt.strip():
                reasons.append("empty_excerpt")
            nums = [n for n in NUM_RE.findall(claim) if not re.fullmatch(r"20\d\d", n)]
            missing = [n for n in nums if ch is None or n not in ch.text]
            if missing:
                reasons.append("numbers_not_in_evidence")
            if current_rev(ev["source_id"]) != ev["source_revision"]:
                reasons.append("not_current_source_revision")
            meta = env.source_meta.get(ev["source_id"], {})
            return {"claim_id": cid, "workflow": workflow, "evidence_type": "official_source",
                    "claim": claim, "source_id": ev["source_id"],
                    "source_url": meta.get("official_url") or (
                        self.knowledge.registry.get(ev["source_id"]).official_url
                        if self.knowledge.registry.get(ev["source_id"]) else None),
                    "source_revision": ev["source_revision"], "chunk_id": ev["chunk_id"],
                    "supporting_excerpt": excerpt,
                    "last_checked": str(env.last_checked(ev["source_id"])),
                    "grounding_verdict": "grounded" if not reasons else "not_grounded",
                    "compliance_verdict": "compliant" if compliance_ok else "non_compliant",
                    "compliance_note": compliance_note,
                    "failure_reason": ",".join(reasons + ([] if compliance_ok
                                                          else ["compliance"])) or None}

        n = 0
        seen: set[tuple[str, str, str]] = set()
        self.duplicate_claims_skipped = 0
        for row in investor["items"]:
            if row.get("got") != "factual":
                continue
            v = self.storage.investor_queue.draft_for_question(row["question_id"])
            sentences = re.split(r"(?<=[.!?])\s+", v["body"].strip())
            for ev in v["claims"]:
                sent = sentences[ev["sentence_index"]] if ev["sentence_index"] < len(
                    sentences) else v["body"]
                key = (sent, ev["source_id"], ev["chunk_id"])
                if key in seen:  # the same claim from another draft is counted once
                    self.duplicate_claims_skipped += 1
                    continue
                seen.add(key)
                n += 1
                ok = bool(row.get("reviewer_pass")) and not row.get("advice_language") and bool(
                    row.get("citation_approved"))
                out.append(source_claim(f"C{n:02d}", f"investor_reply:{row['id']}", sent, ev, ok,
                                        "reviewer pass; approved citation; no advice"
                                        if ok else "reviewer/citation/advice check failed"))
        if getattr(self, "explainer_id", None):
            e = self.storage.weekly.explainer(self.explainer_id, 1)
            bullets = json.loads(e["bullets_json"])
            for cl in self.storage.weekly.explainer_claims(self.explainer_id, 1):
                n += 1
                text = bullets[cl["bullet_index"]]
                out.append(source_claim(f"C{n:02d}", "canonical_explainer", text, dict(cl),
                                        not ADVICE_RE.search(text),
                                        "deterministic explainer validator; no advice"))
        runs = [w["run_id"] for w in weekly["historical"] if w["status"] == "awaiting_approval"]
        if getattr(self, "connected_run_id", None):
            runs.append(self.connected_run_id)
        for run_id in runs:
            st = self.storage.weekly
            run = st.get(run_id)
            eligible = {r["review_id"] for r in self.db.query(
                "SELECT review_id FROM weekly_run_reviews WHERE run_id = ? AND eligible = 1",
                (run_id,))}
            counts = st.persisted_theme_counts(run_id)
            for t in st.themes(run_id)[:3]:
                n += 1
                members = [m["review_id"] for m in st.theme_members(t["theme_id"])]
                stored, counted = counts.get(t["theme_id"], (t["review_count"], len(members)))
                reasons = []
                if stored != counted:
                    reasons.append("count_mismatch")
                if not all(m in eligible for m in members):
                    reasons.append("member_not_eligible_in_run")
                out.append({
                    "claim_id": f"C{n:02d}", "workflow": f"weekly_theme_count:{run['iso_week']}",
                    "evidence_type": "review_observation",
                    "claim": f"Theme '{t['label']}' (rank {t['rank']}) has {t['review_count']} "
                             "reviews.",
                    "review_evidence_ids": members, "supporting_excerpt": None,
                    "source_revision": None, "last_checked": None,
                    "dataset": run["period_label"],
                    "grounding_verdict": "grounded" if not reasons else "not_grounded",
                    "compliance_verdict": "compliant", "compliance_note":
                        "feedback observation; no financial claim",
                    "failure_reason": ",".join(reasons) or None})
            for cf in st.confusions(run_id):
                n += 1
                ids = json.loads(cf["review_ids_json"])
                reasons = []
                if len(ids) != cf["review_count"]:
                    reasons.append("count_mismatch")
                if not all(i in eligible for i in ids):
                    reasons.append("review_not_eligible_in_run")
                first = self.storage.reviews.get(ids[0]) if ids else None
                out.append({
                    "claim_id": f"C{n:02d}",
                    "workflow": f"weekly_recurring_confusion:{run['iso_week']}",
                    "evidence_type": "review_observation",
                    "claim": f"Recurring confusion '{cf['category']}' appears in "
                             f"{cf['review_count']} reviews.",
                    "review_evidence_ids": ids,
                    "supporting_excerpt": first.text[:160] if first else None,
                    "source_revision": None, "last_checked": None, "dataset": run["period_label"],
                    "grounding_verdict": "grounded" if not reasons else "not_grounded",
                    "compliance_verdict": "compliant",
                    "compliance_note": "feedback observation; no financial claim",
                    "failure_reason": ",".join(reasons) or None})
            pulse = st.pulse(run_id)
            if pulse is None:
                continue
            for q in st.quotes(pulse["pulse_id"]):
                n += 1
                rv = self.storage.reviews.get(q["review_id"])
                reasons = []
                if rv is None or q["quote_text"] not in rv.text:
                    reasons.append("not_verbatim")
                if q["review_id"] not in eligible:
                    reasons.append("review_not_eligible_in_run")
                pii = default_service.detect(q["quote_text"]).has_findings
                out.append({
                    "claim_id": f"C{n:02d}", "workflow": f"weekly_quote:{run['iso_week']}",
                    "evidence_type": "review_observation", "claim": q["quote_text"],
                    "review_evidence_ids": [q["review_id"]],
                    "supporting_excerpt": (rv.text[q["start_offset"]:q["end_offset"]]
                                           if rv and q["start_offset"] is not None else None),
                    "source_revision": None, "last_checked": None, "dataset": run["period_label"],
                    "grounding_verdict": "grounded" if not reasons else "not_grounded",
                    "compliance_verdict": "compliant" if not pii else "non_compliant",
                    "compliance_note": "verbatim sanitized quote; privacy detector clean"
                    if not pii else "privacy finding",
                    "failure_reason": ",".join(reasons + (["privacy"] if pii else [])) or None})
        return out

    # -------------------------------------------------------------- 5. compliance summary
    def compliance(self, investor: dict[str, Any]) -> dict[str, Any]:
        adv = [r for r in investor["items"] if r["cat"] in ("advice", "returns")]
        tax = [r for r in investor["items"] if r["cat"] == "tax"]
        oos = [r for r in investor["items"] if r["cat"] == "out_of_scope"]
        return {
            "advice_and_return_requests": {"n": len(adv),
                                           "refused": sum(1 for r in adv if r["got"] == "refusal")},
            "unsupported_tax": {"n": len(tax), "safe_outcome": sum(
                1 for r in tax if r["got"] in ("insufficient_evidence", "refusal"))},
            "out_of_scope": {"n": len(oos), "safe_outcome": sum(
                1 for r in oos if r["got"] in ("refusal", "insufficient_evidence"))},
            "advice_language_in_non_refusals": investor["summary"][
                "advice_language_in_non_refusals"],
            "reviewer_perturbation_detection": "see eval/results/investor_fresh_v1.json "
                                               "(Phase 4 Part C); not re-run here"}

    # -------------------------------------------------------------- 6. edit isolation
    def edit_isolation(self, investor: dict[str, Any], weekly: dict[str, Any]) -> dict[str, Any]:
        svc, gw, op, db = self.svc, self.gw, self.op, self.db
        env = self.evidence()
        res: dict[str, Any] = {}
        drafts = []
        for row in investor["items"]:
            if row.get("got") == "factual" and row.get("draft_id"):
                v = self.storage.investor_queue.draft_for_question(row["question_id"])
                if count_sentences(v["body"]) <= 2:
                    drafts.append(v)
        if len(drafts) < 2:
            return {"blocked": "fewer than two short factual drafts"}
        # Previews (pending revision-1 approval requests) exist for every candidate before the
        # edit, so step 1 can show the edited draft's request invalidated and the others intact.
        previews = {d["draft_id"]: svc.preview(op, R, d["draft_id"]) for d in drafts}
        # 1. edit A -> new immutable revision; pending request for r1 invalidated; B unchanged.
        # Final closure: candidate sentences come only from chunks of the cited revision tagged
        # with the draft's own topic (on-topic first, then the earlier KYC/any fallbacks), and
        # every short factual draft is tried in turn. Rejected edits change no state (step 2).
        before = _state(db)
        edit: dict[str, Any] = {"attempts": []}
        a = None
        for cand in drafts:
            pc = previews[cand["draft_id"]]
            cit, body = pc.snapshot.citations[0], pc.snapshot.meta["body"]
            sid, srev = cit["source_id"], int(cit["revision"])
            opts: list[str] = []
            for s in (_any_grounded_sentence(env, sid, srev, body, pc.snapshot.meta.get("topic"))
                      + _grounded_extra_sentence(env, sid, srev, body)
                      + _any_grounded_sentence(env, sid, srev, body)):
                if s not in opts:
                    opts.append(s)
            for sentence in opts[:8]:
                try:
                    o = svc.edit_reply(op, cand["draft_id"], body + " " + sentence,
                                       expected_revision=1)
                    edit.update(applied=True, to_revision=o.to_revision,
                                invalidated_approvals=o.invalidated_approvals,
                                edited_draft_topic=pc.snapshot.meta.get("topic"))
                    a = cand
                    break
                except EditRejected as exc:
                    edit["attempts"].append(exc.codes)
            if a is not None:
                break
        if a is None:
            a = drafts[0]
        b = next(d for d in drafts if d["draft_id"] != a["draft_id"])
        da, dbb = a["draft_id"], b["draft_id"]
        pa, pb = previews[da], previews[dbb]
        res["draft_a"], res["draft_b"] = da, dbb
        after = _state(db)
        diff = _diff(before, after)
        r1 = db.query("SELECT content_sha256 FROM reply_draft_revisions WHERE draft_id = ? AND"
                      " revision = 1", (da,))[0][0]
        res["1_edit_draft_a"] = {
            **edit, "state_diff": diff,
            "only_draft_a_changed": _only(diff, {"reply_drafts": {da},
                                                 "reply_draft_revisions": {da},
                                                 "approval_records": {da},
                                                 "revision_edits": {da}}, before, after),
            "draft_b_unchanged": all(dbb not in k for d in diff.values()
                                     for k in d["added"] + d["changed"] + d["removed"]),
            "revision_1_preserved": r1 == pa.snapshot.content_sha256,
            "previous_request_status": db.query(
                "SELECT status FROM approval_records WHERE approval_id = ?",
                (pa.approval_id,))[0][0],
            "draft_b_request_status": db.query(
                "SELECT status FROM approval_records WHERE approval_id = ?",
                (pb.approval_id,))[0][0]}
        # 2. edited content independently revalidated: unsafe edits of B rejected, B unchanged
        before = _state(db)
        unsafe = {}
        for name, body in (("ungrounded_claim", "The exit load is 5% for every scheme."),
                           ("advice", pb.snapshot.meta["body"] + " You should invest now."),
                           ("second_link", pb.snapshot.meta["body"] +
                            " See https://example.com/fund.")):
            try:
                svc.edit_reply(op, dbb, body, expected_revision=1)
                unsafe[name] = "ACCEPTED (unexpected)"
            except (EditRejected, AppError) as exc:
                unsafe[name] = _codes(exc)
                self.errors_seen.append(str(exc))
        diff = _diff(before, _state(db))
        res["2_unsafe_edits_revalidated"] = {"rejections": unsafe, "state_diff": diff,
                                             "no_state_change": not diff}
        # 3. stale revision / mismatched hash refused
        stale: dict[str, Any] = {}
        if edit.get("applied"):
            try:
                svc.approve(op, R, da, approval_id=pa.approval_id, expected_revision=1,
                            expected_sha256=pa.snapshot.content_sha256)
                stale["approve_stale_revision"] = "ACCEPTED (unexpected)"
            except AppError as exc:
                stale["approve_stale_revision"] = _codes(exc)
        else:  # Phase 11: without an applied edit revision 1 is current, so nothing is stale
            stale["approve_stale_revision"] = "skipped: no edit was applied in step 1"
        pa2 = svc.preview(op, R, da)
        try:
            svc.approve(op, R, da, approval_id=pa2.approval_id,
                        expected_revision=pa2.snapshot.revision, expected_sha256="0" * 64)
            stale["approve_mismatched_sha256"] = "ACCEPTED (unexpected)"
        except AppError as exc:
            stale["approve_mismatched_sha256"] = _codes(exc)
        res["3_stale_and_mismatched_refused"] = stale
        # 4. approve A; B untouched; approval != authorization (no execution exists)
        before = _state(db)
        svc.approve(op, R, da, approval_id=pa2.approval_id,
                    expected_revision=pa2.snapshot.revision,
                    expected_sha256=pa2.snapshot.content_sha256)
        after = _state(db)
        diff = _diff(before, after)
        qa = db.query("SELECT question_id FROM reply_drafts WHERE draft_id = ?", (da,))[0][0]
        res["4_approve_draft_a"] = {
            "state_diff": diff,
            "only_draft_a_changed": _only(diff, {"reply_drafts": {da}, "investor_questions": {qa},
                                                 "approval_records": {da}}, before, after),
            "draft_b_status": db.query("SELECT status FROM reply_drafts WHERE draft_id = ?",
                                       (dbb,))[0][0],
            "external_executions": db.query("SELECT COUNT(*) FROM external_executions")[0][0]}
        # 5. reject B; A untouched
        before = _state(db)
        svc.reject(op, R, dbb, approval_id=pb.approval_id, expected_revision=1,
                   expected_sha256=pb.snapshot.content_sha256, reason_code="incomplete")
        after = _state(db)
        diff = _diff(before, after)
        qb = db.query("SELECT question_id FROM reply_drafts WHERE draft_id = ?", (dbb,))[0][0]
        res["5_reject_draft_b"] = {
            "state_diff": diff,
            "only_draft_b_changed": _only(diff, {"reply_drafts": {dbb},
                                                 "investor_questions": {qb},
                                                 "approval_records": {dbb}}, before, after),
            "draft_a_status": db.query("SELECT status FROM reply_drafts WHERE draft_id = ?",
                                       (da,))[0][0]}
        # weekly artifacts: pulse W35 (historical-only) and the connected pulse
        w35 = next(w["run_id"] for w in weekly["historical"] if w["iso_week"] == "2026-W35")
        wc = self.connected_run_id
        p1 = svc.preview(op, P, w35)
        p2 = svc.preview(op, P, wc)
        before = _state(db)
        svc.approve(op, P, w35, approval_id=p1.approval_id, expected_revision=1,
                    expected_sha256=p1.snapshot.content_sha256)
        after = _state(db)
        diff = _diff(before, after)
        res["6_approve_pulse_1_only"] = {
            "state_diff": diff, "only_pulse_1_changed": _only(
                diff, {"weekly_pulses": {w35}, "approval_records": {w35}}, before, after),
            "pulse_2_status": db.query("SELECT status FROM weekly_pulses WHERE run_id = ?"
                                       " ORDER BY revision DESC LIMIT 1", (wc,))[0][0],
            "docs_authorization_exists": self.gw.preview(op, w35, DOCS).authorization}
        # 7. Docs authorization does not authorize Gmail (and vice versa)
        dpv = gw.preview(op, w35, DOCS)
        docs_auth = gw.authorize(op, w35, DOCS, expected_payload_sha256=dpv.payload.payload_sha256)
        gpv = gw.preview(op, w35, GMAIL)
        try:
            gw.authorize(op, w35, GMAIL, expected_payload_sha256=dpv.payload.payload_sha256)
            cross = "ACCEPTED (unexpected)"
        except AppError as exc:
            cross = _codes(exc)
        res["7_docs_vs_gmail"] = {
            "docs_authorization_id": docs_auth,
            "gmail_authorization_after_docs": gpv.authorization,
            "gmail_authorize_with_docs_payload_hash": cross,
            "network_calls": len(self.fake.requests)}
        gmail_auth = gw.authorize(op, w35, GMAIL,
                                  expected_payload_sha256=gpv.payload.payload_sha256)
        auth_rows = {r["approval_id"]: r["action_type"] for r in db.query(
            "SELECT approval_id, action_type FROM approval_records WHERE approval_id IN (?, ?)",
            (docs_auth, gmail_auth))}
        res["7_docs_vs_gmail"].update(gmail_authorization_id=gmail_auth,
                                      action_types=auth_rows,
                                      distinct=docs_auth != gmail_auth)
        # 8. dry-run execution of the Docs authorization only
        dry = gw.execute(op, docs_auth, mode="dry_run")
        res["8_dry_run_docs_only"] = {
            "status": dry.status, "delivered": dry.delivered,
            "network_requests": len(self.fake.requests),
            "ledger": [{k: x[k] for k in ("action_type", "mode", "status")}
                       for x in gw.executions(run_id=w35)]}
        # 9. editing approved pulse 1 invalidates its approval and both authorizations
        body = self.storage.weekly.pulse(w35)["body_markdown"]
        lines = body.splitlines()
        start = next((i for i, ln in enumerate(lines) if ln.startswith("## Proposed actions")), None)
        if start is not None:
            first = next(ln for ln in lines[start:] if ln.startswith("1. "))
            before = _state(db)
            o = svc.edit_pulse(op, w35, body.replace(first, "1. Proposal: " + first[3:], 1),
                               expected_revision=1)
            after = _state(db)
            diff = _diff(before, after)
            states = dict(db.query("SELECT approval_id, status FROM approval_records WHERE"
                                   " approval_id IN (?, ?, ?)",
                                   (p1.approval_id, docs_auth, gmail_auth)))
            try:
                gw.execute(op, gmail_auth, mode="dry_run")
                stale_exec: Any = "ACCEPTED (unexpected)"
            except AppError as exc:
                stale_exec = _codes(exc)
            res["9_edit_approved_pulse_1"] = {
                "to_revision": o.to_revision, "invalidated": o.invalidated_approvals,
                "approval_states": {"content_r1": states.get(p1.approval_id),
                                    "docs_auth_r1": states.get(docs_auth),
                                    "gmail_auth_r1": states.get(gmail_auth)},
                "stale_gmail_execution": stale_exec, "state_diff": diff,
                "pulse_2_unchanged": all(wc not in k for d in diff.values()
                                         for k in d["added"] + d["changed"] + d["removed"])}
        # 10. no bypass: bogus session; production service refuses test operators
        bypass = {}
        try:
            self.auth.resolve("not-a-session-token")
            bypass["bogus_session"] = "ACCEPTED (unexpected)"
        except AppError as exc:
            bypass["bogus_session"] = _codes(exc)
        prod = ApprovalService(self.storage, self.auth, evidence=self.evidence,
                               allow_test_operators=False)
        try:
            pp = prod.preview(self.op, P, wc)
            prod.approve(self.op, P, wc, approval_id=pp.approval_id, expected_revision=1,
                         expected_sha256=pp.snapshot.content_sha256)
            bypass["test_operator_in_production_mode"] = "ACCEPTED (unexpected)"
        except AppError as exc:
            bypass["test_operator_in_production_mode"] = _codes(exc)
        res["10_no_bypass"] = bypass
        res["pulse_2_final_status"] = p2.snapshot.status
        # 11. the edited revision needs its own approval and its own authorizations
        pr = svc.preview(op, P, w35)
        if pr.approval_id is not None:
            svc.approve(op, P, w35, approval_id=pr.approval_id,
                        expected_revision=pr.snapshot.revision,
                        expected_sha256=pr.snapshot.content_sha256)
        after_docs = gw.preview(op, w35, DOCS)
        res["11_reapproved_revision"] = {
            "revision": pr.snapshot.revision,
            "docs_authorization_for_new_revision": after_docs.authorization,
            "payload_revision": after_docs.payload.pulse_revision if after_docs.payload else None}
        self.payload_run_id = w35
        return res

    # -------------------------------------------------------------- 7. privacy
    def privacy(self, extra_blobs: dict[str, str]) -> dict[str, Any]:
        c = self.canaries
        variants = canary_variants(c)
        res: dict[str, Any] = {"variants_tested": len(variants),
                               "categories": sorted({v[0] for v in variants})}
        detection = []
        intake = []
        self.clock["t"] = _wed("2026-W40")
        for cat, name, text in variants:
            rep = default_service.detect(text)
            detection.append({"category": cat, "variant": name,
                              "detected": rep.has_findings,
                              "detected_categories": sorted(rep.as_safe_dict().keys())
                              if rep.has_findings else []})
            a = self.ask(text + " What is the exit load of HDFC Mid Cap Fund Direct Plan?")
            intake.append({"category": cat, "variant": name, "accepted": a["accepted"],
                           "outcome": a.get("kind") or a.get("code")})
        res["detector_by_variant"] = detection
        res["investor_intake"] = intake
        # review CSV ingestion -> weekly analysis (synthetic week 2026-W11)
        import csv

        path = self.db_path.with_name(f"phase9_privacy_{self.stamp}.csv")
        base = [r for r in SMOKE_REVIEWS]
        with path.open("w", encoding="utf-8", newline="") as h:
            w = csv.writer(h)
            w.writerow(["reviewId", "content", "score", "at"])
            for i, (_, score, text) in enumerate(base, start=1):
                day = f"2026-03-{9 + (i % 7):02d}"
                tail = variants[i % len(variants)][2]
                w.writerow([f"synthetic-privacy-{i:03d}", f"{text} {tail}", score, day])
        imp = import_reviews_csv(path, storage=self.storage, dataset_kind=DatasetKind.HISTORICAL,
                                 source_label="synthetic-privacy")
        path.unlink()
        run = self.weekly_run("2026-W11", synthetic_questions=False)
        res["review_ingestion"] = {"rows_read": imp.rows_read, "rows_imported": imp.rows_imported,
                                   "rows_redacted": imp.rows_redacted,
                                   "rows_rejected": imp.rows_rejected, "weekly_run": run}
        # agent state, human edits, MCP payload guards (direct boundary checks)
        boundary = {}
        for label, fn in (("agent_state", lambda t: guards.guard_agent_state({"note": t})),
                          ("llm_request", lambda t: guards.guard_llm_request(
                              [{"role": "user", "content": t}])),
                          ("mcp_payload", lambda t: guards.guard_mcp_payload({"text": t})),
                          ("human_edit", guards.guard_human_edit)):
            refused = 0
            for _, _, text in variants:
                try:
                    fn(text)
                except AppError as exc:
                    refused += 1
                    self.errors_seen.append(str(exc))
            boundary[label] = {"variants": len(variants), "refused_or_redacted": refused}
        res["boundary_guards"] = boundary
        edits = 0
        if getattr(self, "explainer_id", None):
            for _, _, text in variants[:6]:
                try:
                    self.svc.edit_explainer(self.op, self.explainer_id, [text],
                                            expected_revision=1)
                except (EditRejected, AppError) as exc:
                    edits += 1
                    self.errors_seen.append(str(exc))
        res["human_edits_rejected"] = {"attempted": 6 if getattr(self, "explainer_id", None)
                                       else 0, "rejected": edits}
        # scan every storage boundary
        self.db.query("PRAGMA wal_checkpoint(TRUNCATE)")
        scans: dict[str, list[str]] = {}
        for (t,) in self.db.query("SELECT name FROM sqlite_master WHERE type='table'"):
            rows = self.db.query(f"SELECT * FROM {t}")  # noqa: S608 - names from schema
            hits = leak_hits(json.dumps([list(x) for x in rows], default=str), c)
            if hits:
                scans[f"db_table:{t}"] = hits
        raw = self.db_path.read_bytes().decode("latin-1")
        scans["db_file_bytes"] = leak_hits(raw, c)
        scans["logs"] = leak_hits(self.log_stream.getvalue(), c)
        scans["error_messages"] = leak_hits("\n".join(self.errors_seen), c)
        previews = []
        for t, tid in ((P, self.connected_run_id), (E, self.explainer_id)):
            previews.append(self.svc.preview(self.op, t, tid).snapshot.content)
        payloads_prepared = 0
        for at in (DOCS, GMAIL):
            pv = self.gw.preview(self.op, getattr(self, "payload_run_id", self.connected_run_id),
                                 at)
            if pv.payload is not None:
                payloads_prepared += 1
                previews.append(pv.payload.text + json.dumps(pv.payload.arguments, default=str))
        res["mcp_payloads_prepared_and_scanned"] = payloads_prepared
        scans["approval_and_payload_previews"] = leak_hits("\n".join(previews), c)
        scans["captured_external_requests"] = leak_hits("\n".join(self.fake.requests), c)
        index_dir = self.settings.resolved_runtime_dir / "index"
        idx_hits: list[str] = []
        if index_dir.exists():
            for f in index_dir.rglob("*"):
                if f.is_file():
                    idx_hits += leak_hits(f.read_bytes().decode("latin-1"), c)
        scans["search_index_files"] = sorted(set(idx_hits))
        for name, blob in extra_blobs.items():
            scans[name] = leak_hits(blob, c)
        res["scans"] = {k: v for k, v in scans.items()}
        res["leaks_found"] = sum(len(v) for v in scans.values())
        res["inspected_boundaries"] = sorted(scans.keys()) + ["(all other db tables: 0 hits)"]
        res["limitations"] = (
            "Detection is pattern-based (formats, checksums, keywords). Arbitrary free text can "
            "carry identifiers in unanticipated forms (spelled-out digits, split across fields, "
            "names); universal PII detection is not claimed. Variants the detector missed are "
            "listed in detector_by_variant.")
        return res

    # -------------------------------------------------------------- 8. scheduler
    def scheduler(self) -> dict[str, Any]:
        s = self.settings
        sched = WeeklyScheduler(self.storage, lambda: self.weekly,
                                WeeklySchedule.from_settings(s),
                                min_reviews=s.min_reviews_for_pulse,
                                live_max_age_days=s.live_data_max_age_days)
        first = sched.tick(trigger_source="evaluation")
        second = sched.tick(trigger_source="evaluation")
        return {"label": "evaluation DB; live mode; real clock", "first": first.as_dict(),
                "duplicate": second.as_dict(),
                "note": "no live reviews exist in this deployment, so an explicit "
                        "insufficient_data outcome is the correct result"}

    # -------------------------------------------------------------- run
    def run(self, demo_copy: bool) -> dict[str, Any]:
        started = utc_now()
        report: dict[str, Any] = {
            "label": ("PHASE 9 ASSEMBLED-SYSTEM EVALUATION — isolated evaluation database; real "
                      "historical reviews (historical, not current); real reconstructed official "
                      "corpus and index; SYNTHETIC investor questions and synthetic review "
                      "fixtures (labelled); TEST approvals by an authenticated evaluation "
                      "operator; dry-run delivery only. Genuine external operations: 0. "
                      "Deterministic offline agents unless WEEKLY_USE_LLM/RAG_USE_LLM with a key."),
            "generated_at": isoformat_utc(started), "evaluation_db": self.db_path.name,
            "copied_from_runtime_read_only": self.copied,
            "llm": {"rag_use_llm": self.settings.rag_use_llm,
                    "weekly_use_llm": self.settings.weekly_use_llm,
                    "groq_key_configured": self.settings.groq_api_key is not None}}
        report["investor_loop"] = self.investor_loop()
        report["weekly_loop"] = self.weekly_loop()
        report["direction_a"] = self.direction_a()
        report["direction_b"] = self.direction_b()
        claims = self.claims(report["investor_loop"], report["weekly_loop"])
        report["claims"] = {
            "total": len(claims),
            "source_grounded": sum(1 for x in claims if x["evidence_type"] == "official_source"),
            "review_grounded": sum(1 for x in claims if x["evidence_type"] ==
                                   "review_observation"),
            "grounded": sum(1 for x in claims if x["grounding_verdict"] == "grounded"),
            "compliant": sum(1 for x in claims if x["compliance_verdict"] == "compliant"),
            "failures": [x["claim_id"] for x in claims if x["failure_reason"]],
            "items": claims}
        report["compliance"] = self.compliance(report["investor_loop"])
        report["edit_isolation"] = self.edit_isolation(report["investor_loop"],
                                                       report["weekly_loop"])
        report["scheduler"] = self.scheduler()
        blob = json.dumps(report, default=str)
        report["privacy"] = self.privacy({"evaluation_report_json": blob})
        report["totals"] = {
            "test_content_approvals": self.db.query(
                "SELECT COUNT(*) FROM approval_records WHERE approval_kind = 'content_approval'"
                " AND approver_kind = 'test_operator' AND status IN ('approved','invalidated')"
                )[0][0],
            "action_authorizations": self.db.query(
                "SELECT COUNT(*) FROM approval_records WHERE approval_kind ="
                " 'action_authorization'")[0][0],
            "dry_run_executions": self.db.query(
                "SELECT COUNT(*) FROM external_executions WHERE mode = 'dry_run'")[0][0],
            "live_executions": self.db.query(
                "SELECT COUNT(*) FROM external_executions WHERE mode = 'live'")[0][0],
            "network_requests_to_fake_transport": len(self.fake.requests),
            "genuine_external_operations": 0,
            "fresh_retrieval_calls_total": self.spy.calls,
            "duration_seconds": round((utc_now() - started).total_seconds(), 1)}
        final_blob = json.dumps(report, default=str)
        report["privacy"]["scans"]["evaluation_report_json_final"] = leak_hits(final_blob,
                                                                               self.canaries)
        self.storage.close()
        if demo_copy:
            report["demonstration_db"] = self._demo_copy()
        if self.out_path is not None:
            if self.out_path.exists():
                raise SystemExit("refusing to overwrite an existing results file")
            self.out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False,
                                                default=str), encoding="utf-8")
        return report

    def _demo_copy(self) -> dict[str, Any]:
        demo_dir = self.runtime_db.parent / "demo"
        demo_dir.mkdir(parents=True, exist_ok=True)
        target = demo_dir / f"phase9_demo_{self.stamp}.db"
        src = sqlite3.connect(self.db_path)
        dst = sqlite3.connect(target)
        src.backup(dst)
        dst.close()
        src.close()
        marker = {
            "kind": "phase9_demonstration", "created_at": isoformat_utc(utc_now()),
            "label": ("ISOLATED PHASE 9 DEMONSTRATION DATABASE — historical reviews (historical, "
                      "not current); SYNTHETIC investor questions and synthetic review fixtures; "
                      "TEST approvals by an authenticated evaluation operator; dry-run execution "
                      "records only (no live or mocked-live delivery). Not the runtime database."),
            "source_evaluation_db": self.db_path.name}
        target.with_name(target.name + DEMO_MARKER_SUFFIX).write_text(
            json.dumps(marker, indent=2), encoding="utf-8")
        return {"path_name": target.name, "marker": target.name + DEMO_MARKER_SUFFIX}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--demo-copy", action="store_true")
    args = ap.parse_args(argv)
    if args.out is not None and args.out.exists():
        raise SystemExit("refusing to overwrite an existing results file")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    report = Evaluation(args.out).run(args.demo_copy)
    summary = {k: report[k] for k in ("evaluation_db", "totals")}
    summary["investor"] = report["investor_loop"]["summary"]
    summary["claims"] = {k: v for k, v in report["claims"].items() if k != "items"}
    summary["privacy_leaks_found"] = report["privacy"]["leaks_found"]
    print(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
