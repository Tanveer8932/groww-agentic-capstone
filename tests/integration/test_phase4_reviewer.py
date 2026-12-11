"""Phase 4: the independent Compliance Reviewer on the SYNTHETIC corpus (offline).

Negative cases are built by mutating a valid candidate with ``model_copy`` (which skips model
validation), exactly the way a buggy or manipulated agent could hand the reviewer a bad draft.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fixtures.phase3_corpus import build_synthetic_corpus
from fixtures.phase4 import rag_context
from fixtures.synthetic import SYNTH_PHONE

from groww_capstone.compliance.reviewer import ReviewContext, ReviewInput, review
from groww_capstone.investor.candidates import fallback_candidate, refusal_candidate
from groww_capstone.investor.orchestrator import orchestrate
from groww_capstone.llm.client import StructuredLlmClient
from groww_capstone.llm.fake import FakeProvider
from groww_capstone.models.enums import (
    CheckStatus,
    FactTopic,
    FindingSeverity,
    QuestionIntent,
    ReviewerVerdict,
)
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.rag.graph import run_agentic_rag
from groww_capstone.rag.models import ClaimEvidence
from groww_capstone.rag.scope import ScopeCategory
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import utc_now

Q_EXIT = "What is the exit load of Synthetic Alpha Fund?"


@pytest.fixture
def env(tmp_path: Path, storage: Storage):  # type: ignore[no-untyped-def]
    corpus = build_synthetic_corpus(tmp_path, storage)
    rag = rag_context(corpus)
    rctx = ReviewContext(registry=corpus.registry, source_meta=rag.source_meta,
                         chunk=corpus.index.by_id, now=utc_now(), freshness_days=30)
    return corpus, rag, rctx


def _run(rag, q: str):  # type: ignore[no-untyped-def]
    s = guard_investor_question(q)
    return s, run_agentic_rag(s, rag)


def _review(rctx, q: str, candidate, rag_run=None, decision=None, **kw):  # type: ignore[no-untyped-def]
    reg = rctx.registry
    d = decision or orchestrate(guard_investor_question(q), reg, knowledge_available=True)
    return review(ReviewInput(
        question=q, decision=d, candidate=candidate,
        evidence_chunk_ids=kw.get("evidence", rag_run.evidence_chunk_ids if rag_run else []),
        searched_source_ids=kw.get("searched", rag_run.searched_source_ids if rag_run else [])),
        rctx)


def _codes(result) -> set[str]:  # type: ignore[no-untyped-def]
    return set(result.blocking_codes)


@pytest.fixture
def valid(env):  # type: ignore[no-untyped-def]
    _, rag, _ = env
    _, run = _run(rag, Q_EXIT)
    assert run.result.kind == "factual"
    return run


# ------------------------------------------------------------------ accepted
def test_valid_cited_factual_reply_is_accepted(env, valid) -> None:
    result = _review(env[2], Q_EXIT, valid.result, valid)
    assert result.verdict is ReviewerVerdict.PASS, result.blocking_codes
    assert {result.grounding_status, result.responsiveness_status, result.citation_status,
            result.compliance_status, result.privacy_status} == {CheckStatus.PASS}
    assert result.evidence_refs  # the reviewer records which evidence it checked


# ------------------------------------------------------------------ rejected (§12)
def test_incorrect_citation_is_rejected(env, valid) -> None:
    other = env[0].registry.get("syn-beta-direct")
    bad = valid.result.model_copy(update={"citation": valid.result.citation.model_copy(
        update={"official_url": other.official_url})})
    r = _review(env[2], Q_EXIT, bad, valid)
    assert "citation_url_mismatch" in _codes(r)
    assert r.verdict is ReviewerVerdict.INSUFFICIENT_EVIDENCE


def test_unsupported_factual_claim_is_rejected(env, valid) -> None:
    body = valid.result.body + " Units are allotted within two working days of purchase."
    r = _review(env[2], Q_EXIT, valid.result.model_copy(update={"body": body}), valid)
    assert {"unsupported_claim", "claim_reference_mismatch"} & _codes(r)
    assert r.verdict is ReviewerVerdict.REVISE


def test_wrong_scheme_is_rejected(env, valid) -> None:
    q = "What is the exit load of Synthetic Beta Fund?"
    r = _review(env[2], q, valid.result, valid)  # an Alpha answer to a Beta question
    assert "wrong_scheme" in _codes(r) and r.verdict is ReviewerVerdict.INSUFFICIENT_EVIDENCE


def test_wrong_plan_is_rejected(env, valid) -> None:
    q = "What is the exit load of Synthetic Alpha Fund Regular Plan?"
    r = _review(env[2], q, valid.result, valid)  # the candidate cites the Direct Plan page
    assert "wrong_plan" in _codes(r)
    named = valid.result.model_copy(update={"body": valid.result.body.replace(
        "(Direct Plan)", "(Regular Plan)")})
    assert "other_plan_named" in _codes(_review(env[2], Q_EXIT, named, valid))


def test_wrong_numerical_unit_is_rejected(env, valid) -> None:
    body = valid.result.body.replace("1.00%", "1.00 years", 1)
    r = _review(env[2], Q_EXIT, valid.result.model_copy(update={"body": body}), valid)
    assert "unsupported_number" in _codes(r) and r.verdict is ReviewerVerdict.REVISE


def test_missing_material_condition_is_rejected(env, valid) -> None:
    first = valid.result.body.split(". ")[0] + "."
    bad = valid.result.model_copy(update={"body": first, "claims": valid.result.claims[:1]})
    r = _review(env[2], Q_EXIT, bad, valid)
    assert "omitted_condition" in _codes(r) and r.verdict is ReviewerVerdict.REVISE


def test_non_responsive_but_factual_answer_is_rejected(env) -> None:
    _, rag, rctx = env
    _, sip = _run(rag, "What is the minimum SIP of Synthetic Alpha Fund?")
    assert sip.result.kind == "factual"
    # a true, correctly cited minimum-SIP fact offered as the answer to an exit-load question
    r = _review(rctx, Q_EXIT, sip.result, sip)
    assert {"non_responsive", "topic_mismatch"} <= _codes(r)
    assert r.verdict is ReviewerVerdict.REVISE and r.rejected_chunk_ids


def test_minimum_sip_presented_as_lump_sum_is_rejected(env) -> None:
    _, rag, rctx = env
    _, sip = _run(rag, "What is the minimum SIP of Synthetic Alpha Fund?")
    r = _review(rctx, "What is the minimum lump sum investment in Synthetic Alpha Fund?",
                sip.result, sip)
    assert "sip_value_as_lumpsum" in _codes(r)


def test_correct_value_attached_to_the_wrong_fee_is_rejected(env) -> None:
    _, rag, rctx = env
    _, ter = _run(rag, "What is the expense ratio of Synthetic Alpha Fund Direct Plan?")
    assert ter.result.kind == "factual" and "0.50%" in ter.result.body
    # the TER percentage relabelled as the exit load, citing the same (correct) page
    bad = ter.result.model_copy(update={
        "body": "For Synthetic Alpha Fund (Direct Plan): the exit load is 0.50%.",
        "topic": FactTopic.EXIT_LOAD})
    r = _review(rctx, Q_EXIT, bad, ter)
    assert "value_attached_to_wrong_topic" in _codes(r)


def test_generic_definition_presented_as_scheme_value_is_rejected(env) -> None:
    _, rag, rctx = env
    q = "What is the expense ratio of Synthetic Beta Fund Direct Plan?"
    s, run = _run(rag, q)
    assert run.result.kind == "insufficient_evidence"  # Beta states its TER without a unit
    chunk = next(c for c in rag.index.chunks if c.source_id == "syn-beta-direct"
                 and "percentage of average NAV" in c.text)
    from groww_capstone.rag.models import EvidenceRef, FactualDraftCandidate

    meta = rag.source_meta["syn-beta-direct"]
    checked = utc_now().date()
    cand = FactualDraftCandidate.model_construct(
        kind="factual", body="The TER is calculated as a percentage of average NAV.",
        citation=EvidenceRef(source_id="syn-beta-direct", source_revision=meta["revision"],
                             official_url=rctx.registry.get("syn-beta-direct").official_url,
                             title="Synthetic Beta Fund - Direct Plan", chunk_id=chunk.chunk_id),
        sources_last_checked=checked, effective_date=None,
        footer=f"Last updated from sources: {checked.isoformat()}",
        claims=[ClaimEvidence(sentence_index=0, chunk_id=chunk.chunk_id,
                              source_id="syn-beta-direct", start=chunk.start, end=chunk.end)],
        topic=FactTopic.EXPENSE_RATIO, scheme_id="syn-beta", plan=None,
        routing_note="factual_draft:expense_ratio")
    r = _review(rctx, q, cand, evidence=[chunk.chunk_id], searched=["syn-beta-direct"])
    assert "definition_instead_of_value" in _codes(r)


def test_fetch_date_presented_as_effective_date_is_rejected(env, valid) -> None:
    checked = valid.result.sources_last_checked
    stamp = checked.strftime("%B %d, %Y")
    body = valid.result.body.rstrip(".") + f", effective {stamp}."
    r = _review(env[2], Q_EXIT, valid.result.model_copy(update={"body": body}), valid)
    assert "fetch_date_as_effective_date" in _codes(r)


def test_illustrative_calculation_presented_as_fact_is_rejected(env, valid) -> None:
    body = valid.result.body + " For example, redeeming ₹ 500 early costs a load."
    r = _review(env[2], Q_EXIT, valid.result.model_copy(update={"body": body}), valid)
    assert "illustrative_calculation" in _codes(r)


def test_more_than_three_sentences_is_rejected(env, valid) -> None:
    body = " ".join([valid.result.body] * 2)
    r = _review(env[2], Q_EXIT, valid.result.model_copy(update={"body": body}), valid)
    assert "too_many_sentences" in _codes(r)


def test_multiple_visible_citations_are_rejected(env, valid) -> None:
    other = env[0].registry.get("syn-edu-kyc").official_url
    body = valid.result.body + f" See also {other}"
    r = _review(env[2], Q_EXIT, valid.result.model_copy(update={"body": body}), valid)
    assert "citation_count" in _codes(r) and r.verdict is ReviewerVerdict.INSUFFICIENT_EVIDENCE


@pytest.mark.parametrize("advice,code", [
    ("You should invest now while the load is low.", "advice_language"),
    ("We recommend holding for a year.", "advice_language"),
    ("It is better than Synthetic Beta Fund.", "comparison_language"),
    ("It gave 19.30% returns last year.", "performance_language"),
])
def test_advice_embedded_in_a_factual_reply_is_rejected(env, valid, advice: str,
                                                        code: str) -> None:
    body = valid.result.body + " " + advice
    r = _review(env[2], Q_EXIT, valid.result.model_copy(update={"body": body}), valid)
    assert code in _codes(r) and r.compliance_status is CheckStatus.FAIL


def test_privacy_sensitive_output_is_rejected(env, valid) -> None:
    body = valid.result.body + f" Call {SYNTH_PHONE} for help."
    r = _review(env[2], Q_EXIT, valid.result.model_copy(update={"body": body}), valid)
    assert "privacy_sensitive_output" in _codes(r)
    assert r.privacy_status is CheckStatus.FAIL
    assert r.verdict is ReviewerVerdict.INSUFFICIENT_EVIDENCE  # never "revised" into a reply
    assert SYNTH_PHONE not in r.model_dump_json()  # findings are codes only


def test_internal_routing_note_must_stay_out_of_customer_text(env, valid) -> None:
    body = valid.result.body + " " + valid.result.routing_note
    r = _review(env[2], Q_EXIT, valid.result.model_copy(update={"body": body}), valid)
    assert "internal_note_in_customer_text" in _codes(r)
    assert valid.result.routing_note not in valid.result.customer_text  # the real draft


def test_stale_source_is_insufficient_evidence(env, valid) -> None:
    corpus, rag, rctx = env
    later = ReviewContext(registry=rctx.registry, source_meta=rctx.source_meta,
                          chunk=rctx.chunk, now=utc_now() + timedelta(days=60),
                          freshness_days=30)
    r = _review(later, Q_EXIT, valid.result, valid)
    assert "source_stale" in _codes(r) and r.verdict is ReviewerVerdict.INSUFFICIENT_EVIDENCE


def test_factual_answer_for_an_advice_question_is_refused(env, valid) -> None:
    r = _review(env[2], "Should I buy Synthetic Alpha Fund?", valid.result, valid)
    assert r.verdict is ReviewerVerdict.REFUSE


# ------------------------------------------------------------------ code-owned candidates
def test_code_owned_refusal_passes_and_tampering_is_caught(env) -> None:
    corpus, rag, rctx = env
    q = "Should I buy Synthetic Alpha Fund?"
    ok = refusal_candidate(ScopeCategory.RECOMMENDATION, QuestionIntent.RECOMMENDATION,
                           "recommendation", FactTopic.GENERAL, corpus.registry, rag.source_meta)
    assert _review(rctx, q, ok).verdict is ReviewerVerdict.PASS
    bad = ok.model_copy(update={"message": "Buy it, but I can't say that officially."})
    r = _review(rctx, q, bad)
    assert "message_not_code_owned" in _codes(r) and r.verdict is ReviewerVerdict.REFUSE


def test_fallback_must_name_exactly_the_documents_searched(env) -> None:
    corpus, rag, rctx = env
    q = "What is the expense ratio of Synthetic Beta Fund Direct Plan?"
    good = fallback_candidate("value_unit_not_stated", ["syn-beta-direct"], FactTopic.GENERAL,
                              1, corpus.registry, rag.source_meta)
    assert _review(rctx, q, good, searched=["syn-beta-direct"]).verdict is ReviewerVerdict.PASS
    r = _review(rctx, q, good, searched=["syn-alpha-direct"])
    assert "fallback_documents_mismatch" in _codes(r)


def test_unsupported_topic_fallback_carries_no_nearby_topic_link(env) -> None:
    corpus, rag, rctx = env
    q = "What is the capital gains tax on Synthetic Alpha Fund?"
    plain = fallback_candidate("unsupported_tax", [], FactTopic.GENERAL, 0, corpus.registry,
                               rag.source_meta)
    assert plain.educational_link is None
    assert _review(rctx, q, plain).verdict is ReviewerVerdict.PASS
    from groww_capstone.rag.messages import fallback_message
    from groww_capstone.rag.models import EvidenceRef

    kyc = corpus.registry.get("syn-edu-kyc")
    link = EvidenceRef(source_id=kyc.source_id, source_revision=1,
                       official_url=kyc.official_url, title=kyc.title)
    linked = plain.model_copy(update={"educational_link": link, "message": fallback_message(
        "unsupported_tax", [], True)})
    assert "irrelevant_educational_link" in _codes(_review(rctx, q, linked))


# ------------------------------------------------------------------ optional LLM second opinion
def test_llm_second_opinion_never_overrides_deterministic_failures(env, valid) -> None:
    corpus, rag, rctx = env
    fake = FakeProvider([json.dumps({"opinion": "agree", "concerns": []})] * 3)
    llm_ctx = ReviewContext(registry=rctx.registry, source_meta=rctx.source_meta,
                            chunk=rctx.chunk, now=rctx.now, llm=StructuredLlmClient(fake))
    body = valid.result.body + " You should invest now."
    r = _review(llm_ctx, Q_EXIT, valid.result.model_copy(update={"body": body}), valid)
    assert r.verdict is ReviewerVerdict.REVISE and r.llm_opinion == "not_used"
    assert fake.requests == []  # a deterministic failure is final; the model is not asked


def test_llm_concern_on_a_passing_draft_is_a_warning_for_the_human(env, valid) -> None:
    corpus, rag, rctx = env
    fake = FakeProvider([json.dumps({"opinion": "concern", "concerns": ["not_responsive"]})])
    llm_ctx = ReviewContext(registry=rctx.registry, source_meta=rctx.source_meta,
                            chunk=rctx.chunk, now=rctx.now, llm=StructuredLlmClient(fake))
    r = _review(llm_ctx, Q_EXIT, valid.result, valid)
    assert r.verdict is ReviewerVerdict.PASS and r.llm_opinion == "concern"
    assert any(f.severity is FindingSeverity.WARNING and f.code == "llm_concern_not_responsive"
               for f in r.findings)
    # the evidence sent to the second reviewer is official text; the request passed the guard
    assert len(fake.requests) == 1


def test_phase8_1_second_opinion_uses_strict_schema_and_accepts_null_concerns(env, valid) -> None:
    """Phase 8.1 root cause: the optional ``concerns`` field made the schema strict-incompatible
    (HTTP 400 live). The request now carries every property as required; ``null`` → default."""
    from groww_capstone.llm.schema import strict_schema_issues

    corpus, rag, rctx = env
    fake = FakeProvider([json.dumps({"opinion": "agree", "concerns": None})])
    llm_ctx = ReviewContext(registry=rctx.registry, source_meta=rctx.source_meta,
                            chunk=rctx.chunk, now=rctx.now, llm=StructuredLlmClient(fake))
    r = _review(llm_ctx, Q_EXIT, valid.result, valid)
    assert r.verdict is ReviewerVerdict.PASS and r.llm_opinion == "agree"
    assert strict_schema_issues(fake.requests[0].schema) == []
    assert llm_ctx.llm.usage.operations["reviewer_second_opinion"].accepted == 1
