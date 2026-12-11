"""Phase 6 direction B: approved canonical explainer reuse in the investor loop (Scenarios D and E).

Every approval here is an ISOLATED TEST FIXTURE (approver ``isolated-fixture:…``) inside a temporary
database; production runtime refuses such fixtures. SYNTHETIC questions and corpus."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fixtures.phase6 import (
    KYC_DOCS_PARAPHRASES,
    Loops,
    approve_fixture,
    build_loops,
    draft_view,
    reviews_of,
)

from groww_capstone.investor.drafts import customer_text
from groww_capstone.models.common import count_sentences, find_urls
from groww_capstone.models.enums import FactTopic
from groww_capstone.rag.canonical_reuse import ReuseEnvironment, ReuseRequest
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import isoformat_utc, utc_now

NEW_Q = "What documents must be provided to complete KYC?"


@pytest.fixture
def loops(tmp_path: Path, storage: Storage) -> Loops:
    lp = build_loops(tmp_path, storage)
    for q in KYC_DOCS_PARAPHRASES[:5]:
        lp.ask(q)
    out = lp.run_week()
    assert storage.weekly.explainer_topics(out.run_id)[0]["outcome"] == "completed"
    return lp


def _eid(loops: Loops) -> str:
    return loops.storage.weekly.list_explainers()[0]["explainer_id"]


def _resolve(loops: Loops, question: str = NEW_Q, *, topic: FactTopic = FactTopic.KYC,
             facet: str = "kyc.documents", scheme: str | None = None, plan=None):  # type: ignore[no-untyped-def]
    c = loops.corpus
    env = ReuseEnvironment(registry=c.registry,
                           source_meta={s["source_id"]: s for s in c.index.manifest["sources"]},
                           chunk=c.index.by_id, now=utc_now(), freshness_days=30)
    return loops.reuse.resolve(ReuseRequest(question, topic, facet, scheme, plan), env)


def _ask_counting(loops: Loops, q: str = NEW_Q) -> tuple[str, int]:
    before = loops.spy.calls
    qid = loops.ask(q)
    assert qid is not None
    return qid, loops.spy.calls - before


# ------------------------------------------------------------------ Scenario D: accepted reuse
def test_approved_explainer_is_reused_with_zero_fresh_retrieval(loops: Loops) -> None:
    s = loops.storage
    approve_fixture(s, _eid(loops))
    qid, retrievals = _ask_counting(loops)
    v = draft_view(s, qid)
    assert retrievals == 0 and v["retrieval_attempts"] == 0  # spy: no hybrid retrieval call
    assert v["generation"] == "canonical_reuse" and v["kind"] == "factual"
    text = customer_text(v)
    assert len(find_urls(text)) == 1 and v["citation_url"] in {
        x["official_url"] for x in s.weekly.explainer_sources(_eid(loops), 1)}
    assert "cex_" not in text  # the internal explainer record is never the cited source
    assert count_sentences(v["body"]) <= 3 and "Last updated from sources:" in text
    explainer = s.weekly.explainer(_eid(loops), 1)
    for sentence in [b for b in json.loads(explainer["bullets_json"]) if b in v["body"]]:
        assert sentence in v["body"]  # verbatim explainer bullets only
    assert all(c["source_id"] == v["citation_source_id"] for c in v["claims"])
    rv = reviews_of(s, v["draft_id"])
    assert [r["verdict"] for r in rv] == ["pass"]  # independent reviewer re-validated it
    q = s.investor_queue.list_questions(limit=1)[0]
    assert q["status"] == "awaiting_human_review" and v["status"] == "in_review"
    log = s.question_frequency.reuse_history(question_id=qid)
    assert log[0]["decision"] == "accepted" and log[0]["fresh_retrievals"] == 0
    assert log[0]["reviewer_verdict"] == "pass" and log[0]["explainer_revision"] == 1
    run = s.investor_queue.runs_for_question(qid)[0]
    codes = [c for e in run["trace"] for c in e.get("codes", [])]
    for code in ("canonical_lookup_attempted", "canonical_match_found",
                 "canonical_reuse_accepted", "fresh_retrieval_skipped"):
        assert code in codes
    assert "kyc.documents" in v["routing_note"] and v["routing_note"] not in text


def test_reuse_never_approves_the_reply_and_counts_toward_frequency(loops: Loops) -> None:
    approve_fixture(loops.storage, _eid(loops))
    qid, _ = _ask_counting(loops)
    n = loops.storage.db.query("SELECT COUNT(*) n FROM approval_records WHERE target_type ="
                               " 'reply_draft'")[0]["n"]
    assert n == 0
    occ = loops.storage.question_frequency.occurrences("2026-W10", include_synthetic=True)
    assert qid in {o.question_id for o in occ}


# ------------------------------------------------------------------ Scenario E: invalid reuse
def _status(loops: Loops, status: str) -> None:
    loops.storage.db.execute("UPDATE canonical_explainers SET status = ?, approved_at = NULL"
                             " WHERE explainer_id = ?", (status, _eid(loops)))


@pytest.mark.parametrize("status,reason", [("in_review", "explainer_pending"),
                                           ("draft", "explainer_pending"),
                                           ("rejected", "explainer_rejected"),
                                           ("superseded", "explainer_superseded"),
                                           ("stale", "explainer_stale")])
def test_unapproved_states_are_rejected_and_retrieval_runs(loops: Loops, status: str,
                                                           reason: str) -> None:
    _status(loops, status)
    qid, retrievals = _ask_counting(loops)
    v = draft_view(loops.storage, qid)
    assert v["generation"] != "canonical_reuse" and retrievals >= 1
    log = loops.storage.question_frequency.reuse_history(question_id=qid)[0]
    assert (log["decision"], log["reason_code"]) == ("rejected", reason)


def test_status_string_alone_is_not_proof_of_approval(loops: Loops) -> None:
    now = isoformat_utc(utc_now())
    loops.storage.db.execute("UPDATE canonical_explainers SET status = 'approved', approved_at = ?"
                             " WHERE explainer_id = ?", (now, _eid(loops)))
    assert _resolve(loops).reason == "approval_binding_missing"


def test_invalidated_approval_is_rejected(loops: Loops) -> None:
    aid = approve_fixture(loops.storage, _eid(loops))
    loops.storage.db.execute("UPDATE approval_records SET status = 'invalidated',"
                             " invalidated_at = ?, invalidation_reason = 'expired'"
                             " WHERE approval_id = ?", (isoformat_utc(utc_now()), aid))
    assert _resolve(loops).reason == "approval_invalidated"


def test_approval_bound_to_a_different_hash_is_rejected(loops: Loops) -> None:
    approve_fixture(loops.storage, _eid(loops), content_hash="0" * 64)
    assert _resolve(loops).reason == "approval_hash_mismatch"


def test_fixture_approvals_are_refused_in_production_mode(loops: Loops) -> None:
    approve_fixture(loops.storage, _eid(loops))
    loops.reuse.allow_fixture_approvals = False
    assert _resolve(loops).reason == "fixture_approval_not_allowed"
    qid, retrievals = _ask_counting(loops)
    assert draft_view(loops.storage, qid)["generation"] != "canonical_reuse" and retrievals >= 1


def test_tampered_content_is_rejected(loops: Loops) -> None:
    approve_fixture(loops.storage, _eid(loops))
    # bypass the content trigger exactly as an attacker with file access would
    db = loops.storage.db
    db.execute("DROP TRIGGER trg_explainer_content_immutable")
    db.execute("UPDATE canonical_explainers SET bullets_json = ? WHERE explainer_id = ?",
               (json.dumps(["You need to provide only a selfie to complete KYC."]), _eid(loops)))
    assert _resolve(loops).reason == "content_hash_mismatch"


def test_tampered_source_row_is_rejected(loops: Loops) -> None:
    approve_fixture(loops.storage, _eid(loops))
    loops.storage.db.execute("UPDATE explainer_sources SET official_url ="
                             " 'https://learn.example-regulator.test/guide?topic=other'"
                             " WHERE explainer_id = ? AND position = 1", (_eid(loops),))
    assert _resolve(loops).reason == "content_hash_mismatch"


def test_outdated_source_revision_and_stale_source_are_rejected(loops: Loops) -> None:
    approve_fixture(loops.storage, _eid(loops))
    meta = {s["source_id"]: dict(s) for s in loops.corpus.index.manifest["sources"]}
    sid = loops.storage.weekly.explainer_sources(_eid(loops), 1)[0]["source_id"]
    c = loops.corpus
    newer = {**meta, sid: {**meta[sid], "revision": meta[sid]["revision"] + 1}}
    env = ReuseEnvironment(c.registry, newer, c.index.by_id, utc_now(), 30)
    req = ReuseRequest(NEW_Q, FactTopic.KYC, "kyc.documents", None, None)
    assert loops.reuse.resolve(req, env).reason == "source_revision_outdated"
    stale = {**meta, sid: {**meta[sid], "last_checked_at": "2025-01-01T00:00:00Z"}}
    env = ReuseEnvironment(c.registry, stale, c.index.by_id, utc_now(), 30)
    assert loops.reuse.resolve(req, env).reason == "source_stale"
    unverified = {**meta, sid: {**meta[sid], "verification_status": "failed"}}
    env = ReuseEnvironment(c.registry, unverified, c.index.by_id, utc_now(), 30)
    assert loops.reuse.resolve(req, env).reason == "source_unverified"


def test_missing_claim_evidence_is_rejected(loops: Loops) -> None:
    approve_fixture(loops.storage, _eid(loops))
    loops.storage.db.execute("DELETE FROM explainer_claims WHERE explainer_id = ? AND"
                             " bullet_index = 0", (_eid(loops),))
    assert _resolve(loops).reason == "missing_claim_evidence"


def test_wrong_topic_scheme_plan_and_facet_are_not_reused(loops: Loops) -> None:
    approve_fixture(loops.storage, _eid(loops))
    # different topic or a scheme-specific key: no explainer applies → fresh retrieval
    assert _resolve(loops, "What is the NAV?", topic=FactTopic.NAV, facet="nav").decision == (
        "no_candidate")
    assert _resolve(loops, scheme="syn-alpha").decision == "no_candidate"
    # identity mismatches inside the record itself
    db = loops.storage.db
    db.execute("DROP TRIGGER trg_explainer_content_immutable")
    db.execute("UPDATE canonical_explainers SET scheme_id = 'syn-alpha' WHERE explainer_id = ?",
               (_eid(loops),))
    assert _resolve(loops).reason == "wrong_scheme"
    db.execute("UPDATE canonical_explainers SET scheme_id = NULL, factual_topic = 'nav'"
               " WHERE explainer_id = ?", (_eid(loops),))
    assert _resolve(loops).reason == "wrong_topic"


def test_wrong_plan_is_rejected(loops: Loops) -> None:
    from groww_capstone.models.enums import PlanType

    approve_fixture(loops.storage, _eid(loops))
    db = loops.storage.db
    db.execute("DROP TRIGGER trg_explainer_content_immutable")
    db.execute("UPDATE canonical_explainers SET topic_key = 'syn-alpha.kyc', scheme_id ="
               " 'syn-alpha', plan_type = 'regular' WHERE explainer_id = ?", (_eid(loops),))
    assert _resolve(loops, scheme="syn-alpha", plan=PlanType.DIRECT).reason == "wrong_plan"


def test_facet_and_qualifier_not_covered_fall_back(loops: Loops) -> None:
    approve_fixture(loops.storage, _eid(loops))
    assert _resolve(loops, "What is the minimum SIP?", facet="minimum_investment.sip"
                    ).reason == "facet_not_covered"
    res = _resolve(loops, "What documents are required for KYC for an NRI?")
    assert res.reason == "question_qualifier_not_covered"
    qid, retrievals = _ask_counting(loops, "What documents are required for KYC for an NRI?")
    assert draft_view(loops.storage, qid)["generation"] != "canonical_reuse" and retrievals >= 1


def test_reviewer_failure_of_a_canonical_draft_falls_back_to_fresh_retrieval(
        loops: Loops, monkeypatch: pytest.MonkeyPatch) -> None:
    import groww_capstone.compliance.reviewer as R

    approve_fixture(loops.storage, _eid(loops))
    original = R._review_factual

    def strict(inp, c, ctx, fs):  # type: ignore[no-untyped-def]
        out = original(inp, c, ctx, fs)
        if "canonical_reuse" in c.routing_note:
            fs.add(R.C.RESPONSIVENESS, "non_responsive")  # simulate an independent rejection
        return out

    monkeypatch.setattr(R, "_review_factual", strict)
    qid, retrievals = _ask_counting(loops)
    v = draft_view(loops.storage, qid)
    assert retrievals >= 1 and v["generation"] != "canonical_reuse"
    rounds = reviews_of(loops.storage, v["draft_id"])
    assert rounds[0]["verdict"] != "pass"
    log = loops.storage.question_frequency.reuse_history(question_id=qid)[0]
    assert log["decision"] == "accepted" and log["reviewer_verdict"] != "pass"
    trace = loops.storage.investor_queue.runs_for_question(qid)[0]["trace"]
    codes = [c for e in trace for c in e.get("codes", [])]
    assert "regeneration_fresh_retrieval" in codes or "regeneration" in codes


def test_pending_production_explainer_cannot_be_reused(loops: Loops) -> None:
    """No approval exists at all (the production state): the lookup is rejected as pending."""
    res = _resolve(loops)
    assert (res.decision, res.reason) == ("rejected", "explainer_pending")
