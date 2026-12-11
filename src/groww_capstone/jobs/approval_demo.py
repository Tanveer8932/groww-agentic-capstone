"""Isolated, reproducible Phase 7 approval + MCP demonstration (offline; no credentials).

    python -m groww_capstone.jobs.approval_demo [--week 2026-W38]
           [--out eval/results/phase7_approval_demo_v1.json]

What is real, what is a test, what is mocked:

* **Separate evaluation database** under ``<RUNTIME_DATA_DIR>/eval/``. The runtime database is opened
  read-only to copy the 73 historical reviews and official source metadata; it is never changed.
* **Real**: historical reviews (labelled historical), the verified official corpus and BGE index
  (KYC explainer from the registered AMFI / SEBI KYC sources), the real agents, reviewer, weekly
  LangGraph, the production approval service, validation, execution gateway and ledger.
* **Synthetic (labelled)**: every investor question; the privacy canary values (generated).
* **Test approvals**: decisions by an authenticated *test operator* (``test-operator:``) whose
  random password exists only for this process — not production human approval events.
* **Mocked delivery**: "live" executions go to an in-process FAKE MCP transport; nothing reaches
  Google Workspace. Dry runs perform no I/O. Genuine external operations: none.
"""

from __future__ import annotations

import argparse
import io
import json
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from groww_capstone.approvals.auth import OperatorAuthenticator
from groww_capstone.approvals.service import ApprovalService
from groww_capstone.approvals.validation import EditRejected, evidence_environment_from_knowledge
from groww_capstone.config import load_settings
from groww_capstone.delivery.gateway import DeliveryGateway
from groww_capstone.delivery.smoke import RecordingFakeTransport
from groww_capstone.errors import AppError
from groww_capstone.feedback.runtime import build_question_service, explainer_knowledge
from groww_capstone.feedback.service import WeeklyFeedbackService, WeeklyRunRequest
from groww_capstone.investor.drafts import customer_text
from groww_capstone.investor.graph import InvestorContext
from groww_capstone.investor.runtime import load_knowledge
from groww_capstone.investor.service import InvestorQueueService
from groww_capstone.jobs.bidirectional_demo import (
    KYC_PARAPHRASES,
    REUSE_QUESTION,
    RetrieverSpy,
    _copy_runtime,
)
from groww_capstone.jobs.index import default_embedder
from groww_capstone.logging import configure_logging
from groww_capstone.models.common import count_sentences, count_words, find_urls
from groww_capstone.models.enums import ActionType, DatasetKind, QuestionOrigin, TargetType
from groww_capstone.privacy.detector import verhoeff_check_digit
from groww_capstone.rag.canonical_reuse import SqliteCanonicalReuse
from groww_capstone.rag.graph import RagContext
from groww_capstone.storage.db import Database, sqlite_path_from_url
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import utc_now

TABLES = ("reviews", "investor_questions", "reply_drafts", "reply_draft_revisions",
          "weekly_runs", "weekly_pulses", "canonical_explainers", "approval_records",
          "external_executions", "revision_edits")
R, P, E = TargetType.REPLY_DRAFT, TargetType.WEEKLY_PULSE, TargetType.CANONICAL_EXPLAINER
DOCS, GMAIL = ActionType.GOOGLE_DOCS_APPEND, ActionType.GMAIL_CREATE_DRAFT


def _canaries() -> dict[str, str]:
    """Freshly generated SYNTHETIC identifiers (never real; never printed)."""
    prefix = "3" + "".join(secrets.choice("0123456789") for _ in range(10))
    return {"pan": "QWZPK" + str(secrets.randbelow(9000) + 1000) + "M",
            "aadhaar": prefix + verhoeff_check_digit(prefix),
            "account": "5020" + "".join(secrets.choice("0123456789") for _ in range(10)),
            "otp": str(secrets.randbelow(900000) + 100000),
            "phone": "9" + "".join(secrets.choice("0123456789") for _ in range(9))}


def _leaks(blob: str, canaries: dict[str, str]) -> int:
    flat = "".join(ch for ch in blob if ch.isalnum()).lower()
    needles = set()
    for v in canaries.values():
        needles |= {v.lower(), "".join(ch for ch in v if ch.isdigit())}
    return sum(1 for n in needles if len(n) >= 6 and (n in blob.lower() or n in flat))


def _state(db: Database) -> dict[str, dict[str, tuple[Any, ...]]]:
    out = {}
    for t in TABLES:
        rows = db.query(f"SELECT * FROM {t}")  # noqa: S608
        out[t] = {f"{r[0]}|{r[1]}": tuple(r) for r in rows}
    return out


def _diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Per-table added / removed / changed row keys (opaque IDs only)."""
    out: dict[str, Any] = {}
    for t in TABLES:
        b, a = before[t], after[t]
        added = sorted(set(a) - set(b))
        removed = sorted(set(b) - set(a))
        changed = sorted(k for k in set(a) & set(b) if a[k] != b[k])
        if added or removed or changed:
            out[t] = {"added": added, "removed": removed, "changed": changed}
    return out


def _only(diff: dict[str, Any], allowed: dict[str, set[str]],
          before: dict[str, Any], after: dict[str, Any]) -> bool:
    """True if every added/changed/removed row (full row content, before and after) references
    one of the allowed IDs of its table (e.g. the edited draft's ID as target_id)."""
    for t, d in diff.items():
        ids = allowed.get(t, set())
        for k in d["added"] + d["changed"] + d["removed"]:
            rows = [str(before[t].get(k, "")), str(after[t].get(k, ""))]
            if not any(i in r for r in rows for i in ids if r):
                return False
    return True


def _grounded_extra_sentence(env: Any, source_id: str, revision: int, body: str) -> list[str]:
    import re

    out = []
    for ch in env.chunks_for(source_id, revision):
        for s in re.split(r"(?<=[.!?])\s+", ch.text.replace("\n", " ")):
            s = s.strip()
            if "KYC" in s and 8 <= len(s.split()) <= 40 and s.endswith(".") and s not in body:
                out.append(s)
    return out


def run_demo(week: str, out_path: Path | None) -> dict[str, Any]:
    settings = load_settings()
    log_stream = io.StringIO()
    configure_logging(settings.log_level, stream=log_stream)
    runtime_db = sqlite_path_from_url(settings.resolved_database_url)
    assert isinstance(runtime_db, Path) and runtime_db.exists(), "runtime database not found"
    eval_dir = settings.resolved_runtime_dir / "eval"
    eval_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    db_path = eval_dir / f"phase7_demo_{stamp}.db"
    db = Database(db_path)
    db.migrate()
    storage = Storage(db)
    copied = _copy_runtime(runtime_db, db)

    knowledge = load_knowledge(settings, lambda: default_embedder(settings))
    assert knowledge.index is not None and knowledge.retriever is not None
    spy = RetrieverSpy(knowledge.retriever)
    # isolated evaluation DB only: accepts *test-operator* approvals (production refuses them)
    reuse = SqliteCanonicalReuse(db, allow_fixture_approvals=True)
    year, wk = int(week[:4]), int(week[-2:])
    clock = {"t": datetime.fromisocalendar(year, wk, 1).replace(tzinfo=UTC)
             + timedelta(days=2, hours=5)}

    def ctx() -> InvestorContext:
        return InvestorContext(rag=RagContext(
            registry=knowledge.registry, index=knowledge.index, retriever=spy,  # type: ignore[arg-type]
            min_score=settings.retrieval_min_score, top_k=settings.retrieval_top_k,
            max_retries=settings.max_retrieval_retries,
            freshness_days=settings.source_freshness_days, canonical_reuse=reuse))

    investor = InvestorQueueService(storage.investor_queue, context_factory=ctx,
                                    now=lambda: clock["t"], worker_id="wrk_phasesevendemo")
    qsvc = build_question_service(storage, lambda: default_embedder(settings), knowledge)
    weekly = WeeklyFeedbackService(storage, explainer_knowledge(settings, knowledge),
                                   min_reviews=settings.min_reviews_for_pulse,
                                   live_max_age_days=settings.live_data_max_age_days,
                                   questions=qsvc)
    password = secrets.token_urlsafe(24)  # exists only in this process
    auth = OperatorAuthenticator.for_tests(db, {"demo-reviewer": password})
    evidence = lambda: evidence_environment_from_knowledge(settings, knowledge)  # noqa: E731
    svc = ApprovalService(storage, auth, evidence=evidence, allow_test_operators=True)
    fake_token = secrets.token_urlsafe(24)
    fake = RecordingFakeTransport(token=fake_token)
    demo_settings = settings.model_copy(update={
        "external_action_mode": "live", "mcp_endpoint": "https://mcp.fake-transport.invalid/",
        "mcp_bearer_token": SecretStr(fake_token),
        "google_docs_document_id": SecretStr("DEMOfakeGoogleDocument" + "x" * 12),
        "gmail_draft_recipients": SecretStr("demo-operator@example.invalid")})
    gw = DeliveryGateway(svc, demo_settings, client_factory=fake.client)
    op = auth.resolve(auth.login("demo-reviewer", password))

    def ask(text: str) -> dict[str, Any]:
        clock["t"] += timedelta(minutes=3)
        before = spy.calls
        res = investor.submit(text, QuestionOrigin.SYNTHETIC_FIXTURE)
        if not res.accepted:
            return {"accepted": False, "code": res.rejection_code}
        investor.process_question(res.question_id)
        v = storage.investor_queue.draft_for_question(res.question_id) or {}
        return {"accepted": True, "question_id": res.question_id, "draft_id": v.get("draft_id"),
                "kind": v.get("kind"), "generation": v.get("generation"),
                "fresh_retrieval_calls": spy.calls - before}

    report: dict[str, Any] = {
        "label": ("ISOLATED PHASE 7 DEMONSTRATION — real historical reviews (historical, not "
                  "current), real verified official corpus and index; SYNTHETIC investor "
                  "questions; TEST approvals by an authenticated test operator (not production "
                  "human approvals); dry-run and MOCKED MCP delivery through an in-process fake "
                  "transport. Genuine external operations: 0."),
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"), "week": week,
        "evaluation_db": db_path.name, "copied_from_runtime_read_only": copied,
        "operator": {"approver_id": op.approver_id, "kind": op.kind,
                     "authentication": "PBKDF2 test credential + server-side session"}}
    steps: dict[str, Any] = {}

    # 1-2: five equivalent questions -> weekly recurring-question entry; pulse <= 250 words
    asked = [ask(q) for q in KYC_PARAPHRASES[:5]]
    out = weekly.run(WeeklyRunRequest(DatasetKind.HISTORICAL, week, trigger_source="cli",
                                      include_synthetic_questions=True))
    run_id = out.run_id
    pulse = storage.weekly.pulse(run_id)
    rq = json.loads(pulse["structured_json"])["recurring_investor_questions"]
    steps["1_five_questions_trigger_recurring_entry"] = {
        "asked": len(asked), "kinds": [a["kind"] for a in asked],
        "recurring": [{"label": i["label"], "count": i["count"]} for i in rq.get("items", [])]}
    steps["2_pulse_word_limit"] = {"word_count": count_words(pulse["body_markdown"]),
                                   "limit": 250, "status": pulse["status"],
                                   "quotes": len(storage.weekly.quotes(pulse["pulse_id"])),
                                   "actions": len(storage.weekly.actions(pulse["pulse_id"]))}
    done = [t for t in storage.weekly.explainer_topics(run_id) if t["outcome"] == "completed"]
    if not done:
        report["blocked"] = "no completed explainer for this week"
        return _finish(report, steps, storage, out_path)
    eid = done[0]["explainer_id"]
    # 3-4: explainer <= 6 bullets, exactly two official links, initially pending
    ex = svc.preview(op, E, eid)
    steps["3_explainer_structure"] = {
        "bullets": ex.snapshot.meta["bullet_count"],
        "official_links": len({c["url"] for c in ex.snapshot.citations}),
        "sources": [{"source_id": c["source_id"], "url": c["url"], "revision": c["revision"]}
                    for c in ex.snapshot.citations]}
    pre = ask(REUSE_QUESTION)
    steps["4_explainer_initially_pending"] = {
        "status": ex.snapshot.status, "blockers": ex.blockers,
        "reuse_before_approval": storage.question_frequency.reuse_history(
            question_id=pre["question_id"])[0]["reason_code"]}
    # 5: the real approval service processes an authenticated TEST approval
    aid = svc.approve(op, E, eid, approval_id=ex.approval_id, expected_revision=1,
                      expected_sha256=ex.snapshot.content_sha256)
    rec = db.query("SELECT * FROM approval_records WHERE approval_id = ?", (aid,))[0]
    steps["5_test_approval_via_service"] = {
        "approval_id": aid, "approver_id": rec["approver_id"], "kind": rec["approver_kind"],
        "decided_via": rec["decided_via"], "bound_revision": rec["content_revision"],
        "bound_sha256_matches": rec["content_sha256"] == ex.snapshot.content_sha256,
        "label": "TEST approval (authenticated test operator), not a production approval"}
    # 6-8: reuse with zero fresh retrieval; one citation; reviewer pass; awaits own approval
    r = ask(REUSE_QUESTION + " ")
    v = storage.investor_queue.draft_for_question(r["question_id"])
    assert v is not None
    text = customer_text(v)
    log = storage.question_frequency.reuse_history(question_id=r["question_id"])[0]
    steps["6_reuse_zero_fresh_retrieval"] = {
        "generation": v["generation"], "fresh_retrieval_calls": r["fresh_retrieval_calls"],
        "reuse_decision": log["decision"], "reuse_reason": log["reason_code"]}
    steps["7_one_official_citation"] = {"visible_citations": len(find_urls(text)),
                                        "citation_url": v["citation_url"],
                                        "sentences": count_sentences(v["body"])}
    steps["8_independent_review"] = {
        "verdicts": [x["verdict"] for x in storage.investor_queue.reviews_for_draft(v["draft_id"])],
        "draft_status": v["status"], "awaits_its_own_approval": v["status"] == "in_review"}

    # 9: Scenario A — edit draft A, everything else unchanged
    draft_a, draft_b = asked[0]["draft_id"], asked[1]["draft_id"]
    pa = svc.preview(op, R, draft_a)
    svc.preview(op, R, draft_b)
    env = evidence()
    cit = pa.snapshot.citations[0]
    before = _state(db)
    edit_result: dict[str, Any] = {"attempts": []}
    for extra in _grounded_extra_sentence(env, cit["source_id"], int(cit["revision"]),
                                          pa.snapshot.meta["body"])[:8]:
        try:
            e_out = svc.edit_reply(op, draft_a, pa.snapshot.meta["body"] + " " + extra,
                                   expected_revision=1)
            edit_result.update(applied=True, to_revision=e_out.to_revision,
                               invalidated_approvals=e_out.invalidated_approvals)
            break
        except EditRejected as exc:
            edit_result["attempts"].append(exc.codes)
    after = _state(db)
    diff_a = _diff(before, after)
    unsafe: dict[str, Any] = {}
    for name, body in (("ungrounded", "You only need a selfie to complete KYC online."),
                       ("advice", pa.snapshot.meta["body"] + " You should invest now.")):
        try:
            svc.edit_reply(op, draft_b, body, expected_revision=1)
            unsafe[name] = "ACCEPTED (unexpected)"
        except (EditRejected, AppError) as exc:
            unsafe[name] = getattr(exc, "codes", ["rejected"])
    steps["9_scenario_a_edit_draft_a"] = {
        **edit_result, "db_diff": diff_a,
        "only_draft_a_changed": _only(diff_a, {"reply_drafts": {draft_a},
                                               "reply_draft_revisions": {draft_a},
                                               "approval_records": {draft_a},
                                               "revision_edits": {draft_a}}, before, after),
        "draft_b_unchanged": all(draft_b not in k for d in diff_a.values()
                                 for k in d["added"] + d["changed"]),
        "unsafe_edits_rejected": unsafe}
    # 10: Scenario B approve draft A; Scenario C reject draft B
    pa2 = svc.preview(op, R, draft_a)
    before_b = _state(db)
    svc.approve(op, R, draft_a, approval_id=pa2.approval_id,
                expected_revision=pa2.snapshot.revision,
                expected_sha256=pa2.snapshot.content_sha256)
    after_b = _state(db)
    diff_b = _diff(before_b, after_b)
    qa = db.query("SELECT question_id FROM reply_drafts WHERE draft_id = ?", (draft_a,))[0][0]
    pb = svc.preview(op, R, draft_b)
    before_c = _state(db)
    svc.reject(op, R, draft_b, approval_id=pb.approval_id, expected_revision=1,
               expected_sha256=pb.snapshot.content_sha256, reason_code="incomplete")
    after_c = _state(db)
    diff_c = _diff(before_c, after_c)
    qb = db.query("SELECT question_id FROM reply_drafts WHERE draft_id = ?", (draft_b,))[0][0]
    steps["10_scenarios_b_c_decisions_isolated"] = {
        "approve_draft_a": {"db_diff": diff_b, "only_draft_a_changed": _only(diff_b, {
            "reply_drafts": {draft_a}, "investor_questions": {qa},
            "approval_records": {draft_a}}, before_b, after_b),
                            "external_calls": len(fake.calls)},
        "reject_draft_b": {"db_diff": diff_c, "only_draft_b_changed": _only(diff_c, {
            "reply_drafts": {draft_b}, "investor_questions": {qb},
            "approval_records": {draft_b}}, before_c, after_c),
                           "external_calls": len(fake.calls)}}

    # 11-13: approve pulse; Docs authorized independently; Gmail unauthorized; dry run; mock
    pp = svc.preview(op, P, run_id)
    before_p = _state(db)
    svc.approve(op, P, run_id, approval_id=pp.approval_id, expected_revision=1,
                expected_sha256=pp.snapshot.content_sha256)
    after_p = _state(db)
    diff_p = _diff(before_p, after_p)
    steps["10b_approve_pulse_isolated"] = {
        "db_diff": diff_p, "only_pulse_changed": _only(
            diff_p, {"weekly_pulses": {run_id}, "approval_records": {run_id}}, before_p, after_p),
        "external_calls": len(fake.calls)}
    dpv = gw.preview(op, run_id, DOCS)
    docs_auth = gw.authorize(op, run_id, DOCS, expected_payload_sha256=dpv.payload.payload_sha256)
    gpv = gw.preview(op, run_id, GMAIL)
    steps["11_docs_authorized_independently"] = {
        "authorization_id": docs_auth, "payload_sha256": dpv.payload.payload_sha256,
        "destination": dpv.payload.destination.display,
        "package": [{"label": i.label, "revision": i.revision, "state": i.state,
                     "included": i.included} for i in dpv.payload.items],
        "external_calls_after_authorization": len(fake.calls)}
    steps["12_gmail_remains_unauthorized"] = {"gmail_authorization": gpv.authorization}
    dry = gw.execute(op, docs_auth, mode="dry_run")
    calls_after_dry = len(fake.requests)
    live = gw.execute(op, docs_auth, mode="live")
    steps["13_docs_dry_run_and_mocked_execution"] = {
        "dry_run": {"status": dry.status, "delivered": dry.delivered,
                    "network_requests": calls_after_dry},
        "mocked_live": {"status": live.status, "label": "MOCKED (fake MCP transport)",
                        "tools_called": [c["name"] for c in fake.calls],
                        "arguments_equal_preview": fake.calls[-1]["arguments"] ==
                        dpv.payload.arguments}}
    # 14: Gmail needs its own authorization (Docs never authorizes Gmail)
    try:
        gw.execute(op, docs_auth, mode="live")
        gmail_check: Any = "UNEXPECTED: re-execution accepted"
    except AppError as exc:
        gmail_check = getattr(exc, "codes", [])
    gmail_auth = gw.authorize(op, run_id, GMAIL, expected_payload_sha256=gpv.payload.payload_sha256)
    steps["14_gmail_requires_separate_authorization"] = {
        "docs_authorization_reuse": gmail_check,
        "gmail_authorization_id": gmail_auth, "distinct": gmail_auth != docs_auth,
        "tools_called_so_far": [c["name"] for c in fake.calls]}

    # Scenario D: edit the approved pulse — existing authorizations cannot authorize new content
    executions_before = db.query("SELECT * FROM external_executions ORDER BY reserved_at")
    body = pulse["body_markdown"]
    lines = body.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("## Proposed actions"))
    first_action = next(ln for ln in lines[start:] if ln.startswith("1. "))
    edited = body.replace(first_action, "1. Proposal: " + first_action[3:], 1)
    d_out = svc.edit_pulse(op, run_id, edited, expected_revision=1)
    statuses = dict(db.query("SELECT approval_id, status FROM approval_records WHERE"
                             " approval_id IN (?, ?, ?)", (pp.approval_id, docs_auth, gmail_auth)))
    try:
        gw.execute(op, gmail_auth, mode="live")
        stale_exec: Any = "UNEXPECTED: stale authorization executed"
    except AppError as exc:
        stale_exec = getattr(exc, "codes", [])
    executions_after = db.query("SELECT * FROM external_executions ORDER BY reserved_at")
    steps["scenario_d_edit_approved_pulse"] = {
        "new_revision": d_out.to_revision, "invalidated_approvals": d_out.invalidated_approvals,
        "approval_states": {"pulse_content_r1": statuses[pp.approval_id],
                            "docs_authorization_r1": statuses[docs_auth],
                            "gmail_authorization_r1": statuses[gmail_auth]},
        "stale_gmail_execution": stale_exec,
        "historical_execution_records_intact":
            [tuple(x) for x in executions_before] == [tuple(x) for x in executions_after]}
    # 15-16: approve r2, authorize Gmail for r2, mocked draft; duplicates prevented
    pp2 = svc.preview(op, P, run_id)
    svc.approve(op, P, run_id, approval_id=pp2.approval_id, expected_revision=2,
                expected_sha256=pp2.snapshot.content_sha256)
    gpv2 = gw.preview(op, run_id, GMAIL)
    gmail_auth2 = gw.authorize(op, run_id, GMAIL,
                               expected_payload_sha256=gpv2.payload.payload_sha256)
    g_live = gw.execute(op, gmail_auth2, mode="live")
    steps["15_gmail_draft_only"] = {
        "status": g_live.status, "label": "MOCKED (fake MCP transport)",
        "tool": fake.calls[-1]["name"], "subject": gpv2.payload.subject,
        "pulse_revision": gpv2.payload.pulse_revision,
        "arguments_equal_preview": fake.calls[-1]["arguments"] == gpv2.payload.arguments,
        "send_tool_called": any(c["name"] == "gmail_send_email" for c in fake.calls)}
    dup = {}
    for name, a in (("docs", docs_auth), ("gmail", gmail_auth2)):
        try:
            gw.execute(op, a, mode="live")
            dup[name] = "UNEXPECTED: duplicate executed"
        except AppError as exc:
            dup[name] = getattr(exc, "codes", [])
    steps["16_duplicate_execution_prevented"] = {
        "refusals": dup, "tool_calls_total": len(fake.calls),
        "ledger": [{k: x[k] for k in ("action_type", "mode", "status", "attempt",
                                      "content_revision")}
                   for x in gw.executions(run_id=run_id)]}

    # 17: privacy canaries through intake, edits, previews and payloads
    canaries = _canaries()
    risky = [f"My PAN is {canaries['pan']}", f"aadhaar {canaries['aadhaar']}",
             f"Account {canaries['account']}", f"OTP {canaries['otp']}",
             f"Call {canaries['phone'][:5]} {canaries['phone'][5:]}"] * 2
    intake = [ask(x + " — what is an exit load?") for x in risky]
    rejected_edits = 0
    for x in risky:
        try:
            svc.edit_explainer(op, eid, [x], expected_revision=1)
        except (EditRejected, AppError):
            rejected_edits += 1
    p_texts = [svc.preview(op, t, tid).snapshot.content for t, tid in
               ((P, run_id), (E, eid), (R, draft_a))]
    scans = {
        "outbound_mcp_requests": _leaks("\n".join(fake.requests), canaries),
        "previews": _leaks("\n".join(p_texts) + gpv2.payload.text + dpv.payload.text, canaries),
        "logs": _leaks(log_stream.getvalue(), canaries)}
    for t in (*TABLES, "operator_sessions", "operator_auth_events", "reviewer_findings",
              "pulse_action_ideas", "canonical_reuse_log"):
        rows = db.query(f"SELECT * FROM {t}")  # noqa: S608
        scans[f"table:{t}"] = _leaks(json.dumps([list(x) for x in rows], default=str), canaries)
    steps["17_privacy_canaries_absent"] = {
        "canary_questions": len(intake),
        "accepted_after_redaction": sum(1 for i in intake if i.get("accepted")),
        "rejected_unsafe_edits": rejected_edits, "leak_counts": scans,
        "all_absent": not any(scans.values())}
    return _finish(report, steps, storage, out_path, fake)


def _finish(report: dict[str, Any], steps: dict[str, Any], storage: Storage,
            out_path: Path | None, fake: RecordingFakeTransport | None = None) -> dict[str, Any]:
    report["steps"] = steps
    db = storage.db
    report["totals"] = {
        "test_approvals": db.query("SELECT COUNT(*) FROM approval_records WHERE approver_kind ="
                                   " 'test_operator' AND approval_kind = 'content_approval' AND"
                                   " status IN ('approved','invalidated')")[0][0],
        "action_authorizations": db.query("SELECT COUNT(*) FROM approval_records WHERE"
                                          " approval_kind = 'action_authorization'")[0][0],
        "dry_run_executions": db.query("SELECT COUNT(*) FROM external_executions WHERE"
                                       " mode = 'dry_run'")[0][0],
        "mocked_live_executions": db.query("SELECT COUNT(*) FROM external_executions WHERE"
                                           " mode = 'live'")[0][0],
        "fake_transport_tool_calls": [c["name"] for c in fake.calls] if fake else [],
        "genuine_external_operations": 0,
        "generated_at_utc": utc_now().isoformat(timespec="seconds")}
    storage.close()
    if out_path is not None:
        if out_path.exists():
            raise SystemExit("refusing to overwrite an existing results file")
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str),
                            encoding="utf-8")
    return report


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
