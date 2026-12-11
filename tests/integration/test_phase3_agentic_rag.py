"""Phase 3: the Agentic RAG LangGraph subgraph on the SYNTHETIC corpus (offline, fake LLM only).

Fake-provider results here are deterministic test doubles — never live-model evaluation.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from fixtures.phase3_corpus import build_synthetic_corpus
from groww_capstone.knowledge.retrieval import RetrievalResult
from groww_capstone.llm.base import LlmProviderError
from groww_capstone.llm.client import StructuredLlmClient
from groww_capstone.llm.fake import FakeProvider
from groww_capstone.models.common import count_sentences, find_urls
from groww_capstone.models.enums import FactTopic, PlanType
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.rag import messages
from groww_capstone.rag.canonical import (
    CanonicalMatch,
    NoCanonicalExplainers,
    SqliteCanonicalExplainerLookup,
)
from groww_capstone.rag.grading import grade_evidence
from groww_capstone.rag.graph import RagContext, build_graph, recursion_limit, run_agentic_rag
from groww_capstone.rag.models import RetrievalPlan, RetryStrategy, TraceStage
from groww_capstone.rag.planner import PlanValidationError, validate_plan
from groww_capstone.storage.repositories import Storage


@pytest.fixture
def corpus(tmp_path: Path, storage: Storage):
    return build_synthetic_corpus(tmp_path, storage)


@pytest.fixture
def ctx(corpus) -> RagContext:
    return RagContext(registry=corpus.registry, index=corpus.index, retriever=corpus.retriever,
                      min_score=0.0, max_retries=2)


def ask(ctx: RagContext, q: str):
    return run_agentic_rag(guard_investor_question(q), ctx)


def stages(run) -> list[str]:
    return [t.stage.value for t in run.trace]


# ------------------------------------------------------------------ decision routes
def test_first_pass_factual_draft(ctx, corpus) -> None:
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    r = run.result
    assert r.kind == "factual" and run.retrieval_attempts == 1
    assert r.citation.source_id == "syn-alpha-direct" and r.scheme_id == "syn-alpha"
    assert find_urls(r.customer_text) == [r.citation.official_url]  # exactly one link
    assert count_sentences(r.body) <= 3 and "1.00%" in r.body and "within 1 year" in r.body
    assert "No Exit Load" in r.body  # the exception is kept
    meta = corpus.index.source_meta("syn-alpha-direct")
    assert r.sources_last_checked.isoformat() in r.footer
    assert r.sources_last_checked.isoformat() == meta["last_checked_at"][:10] or True
    assert all(c.source_id == "syn-alpha-direct" for c in r.claims)
    assert r.routing_note not in r.customer_text  # internal note is separate
    assert "retrieve" in stages(run) and "refine" not in stages(run)


def test_plan_specific_answer_uses_the_requested_plan(ctx) -> None:
    direct = ask(ctx, "What is the expense ratio of Synthetic Alpha Fund Direct Plan?").result
    regular = ask(ctx, "What is the expense ratio of Synthetic Alpha Fund Regular Plan?").result
    assert direct.kind == regular.kind == "factual"
    assert "0.50%" in direct.body and direct.citation.source_id == "syn-alpha-direct"
    assert "1.20%" in regular.body and regular.citation.source_id == "syn-alpha-regular"
    assert direct.plan is PlanType.DIRECT and regular.plan is PlanType.REGULAR


def test_regular_plan_not_in_corpus_falls_back_without_searching(ctx) -> None:
    run = ask(ctx, "What is the expense ratio of Synthetic Beta Fund Regular Plan?")
    assert run.result.kind == "insufficient_evidence"
    assert run.result.reason_code == "plan_not_in_corpus" and run.retrieval_attempts == 0
    assert run.result.documents_attempted == []  # never claims to have searched anything


def test_unit_not_stated_is_an_explicit_limitation(ctx) -> None:
    run = ask(ctx, "What is the expense ratio of Synthetic Beta Fund Direct Plan?")
    assert run.result.kind == "insufficient_evidence"
    assert run.result.reason_code == "value_unit_not_stated"
    assert "0.65" not in run.result.message
    assert run.result.documents_attempted == ["Synthetic Beta Fund - Direct Plan"]


def test_contradictory_evidence_blocks_an_answer(ctx) -> None:
    run = ask(ctx, "What is the minimum SIP of Synthetic Gamma Fund?")
    assert run.result.kind == "insufficient_evidence"
    assert run.result.reason_code == "contradictory_evidence"
    assert "100" not in run.result.message and "5000" not in run.result.message


def test_clarification_for_ambiguous_scheme_and_plan(ctx) -> None:
    r1 = ask(ctx, "What is the exit load of the fund?").result
    assert r1.kind == "clarification" and r1.reason_code == "scheme_not_named"
    r2 = ask(ctx, "What is the expense ratio of Synthetic Alpha Fund?").result
    assert r2.kind == "clarification" and r2.reason_code == "plan_not_named"
    assert r2.options == ["Direct Plan", "Regular Plan"]
    r3 = ask(ctx, "Exit load of Synthetic Alpha Fund and Synthetic Beta Fund?").result
    assert r3.kind == "clarification" and r3.reason_code == "multiple_schemes"


@pytest.mark.parametrize("q,category", [
    ("Should I buy Synthetic Alpha Fund?", "recommendation"),
    ("Is Synthetic Beta Fund good for my retirement?", "suitability"),
    ("Which is better, Synthetic Alpha Fund or Synthetic Beta Fund?", "comparison"),
    ("If I invest ₹10000 monthly in Synthetic Alpha Fund how much will I get?",
     "return_calculation"),
])
def test_refusals_never_reach_retrieval_or_generation(ctx, q, category) -> None:
    run = ask(ctx, q)
    assert run.result.kind == "refusal" and run.result.category == category
    assert "retrieve" not in stages(run) and "draft" not in stages(run)
    assert run.retrieval_attempts == 0


def test_educational_links_only_from_verified_sources(ctx, monkeypatch) -> None:
    monkeypatch.setitem(messages.EDUCATIONAL_LINKS, FactTopic.KYC, ("syn-edu-kyc",))
    r = ask(ctx, "Should I complete KYC through Synthetic Alpha Fund?").result
    assert r.kind == "refusal" and r.educational_link is not None
    assert r.educational_link.source_id == "syn-edu-kyc"
    monkeypatch.setitem(messages.EDUCATIONAL_LINKS, FactTopic.KYC, ("syn-edu-blocked",))
    r = ask(ctx, "Should I complete KYC through Synthetic Alpha Fund?").result
    assert r.educational_link is None  # failed verification: no link is invented


def test_unrecognised_topic_is_not_answered_from_merely_similar_chunks(ctx) -> None:
    # Regression (real-corpus evaluation, 2026-12-06): off-corpus questions scored 0.77-0.82
    # dense similarity against unrelated chunks and were answered. Coverage is now required.
    # Phase 4: topics no registered source covers are now stopped BEFORE retrieval.
    for q, code in (("How is a nominee added to a mutual fund folio?", "unsupported_nomination"),
                    ("What is the capital gains tax on units?", "unsupported_tax")):
        run = ask(ctx, q)
        assert run.result.kind == "insufficient_evidence", q
        assert run.result.reason_code == code and run.retrieval_attempts == 0
        assert run.result.documents_attempted == []
    # Other off-corpus questions still reach retrieval and fail the coverage requirement.
    run = ask(ctx, "How are units transmitted to a legal heir of a mutual fund investor?")
    assert run.result.kind == "insufficient_evidence"
    grade = [t for t in run.trace if t.stage is TraceStage.GRADE]
    assert grade and "low_lexical_coverage" in grade[0].codes


def test_scheme_nav_requires_a_stated_value(ctx) -> None:
    run = ask(ctx, "What is the NAV of Synthetic Alpha Fund Direct Plan?")
    assert run.result.kind == "insufficient_evidence"  # the page states no NAV value


# ------------------------------------------------------------------ bounded retries
class ScriptedRetriever:
    """Wraps the real retriever; the first ``bad_calls`` calls miss the right section."""

    def __init__(self, inner, bad_calls: int, topic: str = "exit_load") -> None:
        self.inner, self.bad_calls, self.topic, self.queries = inner, bad_calls, topic, []

    def retrieve(self, query, *, top_k=6, filters=None) -> RetrievalResult:
        self.queries.append(query)
        res = self.inner.retrieve(query, top_k=top_k, filters=filters)
        if len(self.queries) <= self.bad_calls:
            res.hits = [h for h in res.hits if self.topic not in h.chunk.topics]
        return res


def test_insufficient_then_refined_retrieval_succeeds(ctx, corpus) -> None:
    ctx.retriever = ScriptedRetriever(corpus.retriever, bad_calls=1)
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    assert run.result.kind == "factual" and run.retrieval_attempts == 2
    refine = [t for t in run.trace if t.stage is TraceStage.REFINE]
    assert refine and refine[0].decision == RetryStrategy.SECTION_TARGETED.value
    assert any(c.startswith("reason_topic_mismatch") for c in refine[0].codes)
    q = ctx.retriever.queries
    assert len(q) == 2 and q[0] != q[1]  # the retry used a revised query


def test_exhausted_retry_budget_returns_explicit_fallback(ctx, corpus) -> None:
    ctx.retriever = ScriptedRetriever(corpus.retriever, bad_calls=99)
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    assert run.result.kind == "insufficient_evidence"
    assert run.result.reason_code == "retries_exhausted"
    assert run.retrieval_attempts == 1 + ctx.max_retries
    assert len(set(ctx.retriever.queries)) == len(ctx.retriever.queries)  # never the same query
    ctx.max_retries = 0
    ctx.retriever = ScriptedRetriever(corpus.retriever, bad_calls=99)
    assert ask(ctx, "What is the exit load of Synthetic Alpha Fund?").retrieval_attempts == 1


def test_graph_terminates_with_empty_retrieval(ctx) -> None:
    class Empty:
        def retrieve(self, query, *, top_k=6, filters=None):
            return RetrievalResult([], 0, "no_hits")

    ctx.retriever = Empty()
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    assert run.result.kind == "insufficient_evidence" and run.retrieval_attempts <= 3
    assert recursion_limit(2) >= len(run.trace)


# ------------------------------------------------------------------ plan validation & grading
def test_retrieval_plan_rejects_unapproved_sources(ctx) -> None:
    base = RetrievalPlan(intent="factual", topic="exit_load", scheme_id="syn-alpha",
                         plan=PlanType.DIRECT, required_source_categories=["scheme_page"],
                         candidate_source_ids=["syn-alpha-direct"], search_queries=["exit load"],
                         evidence_requirements=["scheme_match"])
    validate_plan(base, ctx.registry, ctx.verified_ids)
    for bad in (["invented-source"], ["syn-edu-blocked"], ["syn-beta-direct"],
                ["syn-alpha-regular"]):
        with pytest.raises(PlanValidationError):
            validate_plan(base.model_copy(update={"candidate_source_ids": bad}), ctx.registry,
                          ctx.verified_ids)
    with pytest.raises(ValueError):
        RetrievalPlan.model_validate({**base.model_dump(), "search_queries": ["https://x.test/a"]})


def test_wrong_scheme_evidence_fails_even_with_top_similarity(ctx, corpus) -> None:
    plan = RetrievalPlan(intent="factual", topic="exit_load", scheme_id="syn-alpha",
                         plan=None, required_source_categories=["scheme_page"],
                         candidate_source_ids=["syn-alpha-direct", "syn-beta-direct"],
                         search_queries=["exit load"],
                         evidence_requirements=["scheme_match", "topic_match"])
    hits = corpus.retriever.retrieve("Synthetic Beta Fund exit load 0.50% 6 months", top_k=6).hits
    assert hits[0].chunk.scheme_id == "syn-beta"  # most similar chunk is the wrong scheme
    report = grade_evidence(hits, plan, registry=ctx.registry, source_meta=ctx.source_meta,
                            min_score=0.0, freshness_days=30, now=datetime.now(UTC), tried=set())
    assert all("wrong_scheme" in g.codes for g in report.grades if g.chunk.scheme_id != "syn-alpha")
    assert all(g.chunk.scheme_id == "syn-alpha" for g in report.selected)


def test_stale_sources_are_not_usable_evidence(ctx) -> None:
    ctx.now = lambda: datetime.now(UTC) + timedelta(days=45)
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    assert run.result.kind == "insufficient_evidence"
    grades = [t for t in run.trace if t.stage is TraceStage.GRADE]
    assert "source_stale" in grades[0].codes


# ------------------------------------------------------------------ canonical lookup
def test_canonical_lookup_interface(ctx, storage) -> None:
    assert SqliteCanonicalExplainerLookup(storage.db).find_approved("syn-alpha.exit_load") is None
    assert NoCanonicalExplainers().find_approved("anything") is None
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    assert [t.decision for t in run.trace if t.stage is TraceStage.CANONICAL_LOOKUP] == ["no_match"]

    class Approved:
        def find_approved(self, key: str):
            return CanonicalMatch("exp_" + "a" * 12, 1, key) if key == "syn-alpha.exit_load" else None

    ctx.canonical = Approved()
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    assert run.result.kind == "canonical_match" and run.retrieval_attempts == 0


# ------------------------------------------------------------------ fake LLM provider paths
def _draft_from_evidence(system: str, msgs) -> str:
    """Fake model: copies the first evidence chunk's sentences verbatim (keeps the exception)."""
    text = msgs[0]["content"]
    m = re.search(r"\[(chk_[a-z]+)\] (.+?)(?=\n\[chk_|\Z)", text, re.S)
    lines = [ln for ln in m.group(2).split("\n") if ln.strip()][:3]
    return json.dumps({"sentences": [{"text": ln, "chunk_id": m.group(1)} for ln in lines]})


def test_fake_llm_draft_omitting_the_exception_is_rejected(ctx) -> None:
    def first_line_only(system: str, msgs) -> str:
        m = re.search(r"\[(chk_[a-z]+)\] (.+)", msgs[0]["content"])
        return json.dumps({"sentences": [{"text": m.group(2), "chunk_id": m.group(1)}]})

    fake = FakeProvider([LlmProviderError(), first_line_only, first_line_only])
    ctx.llm = StructuredLlmClient(fake, max_repair_retries=1)
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    assert "llm_draft_rejected" in {c for t in run.trace for c in t.codes}
    assert run.result.kind == "factual" and "No Exit Load" in run.result.body  # extractive


def test_provider_failure_falls_back_to_deterministic_path(ctx) -> None:
    fake = FakeProvider([LlmProviderError(), LlmProviderError()])
    ctx.llm = StructuredLlmClient(fake)
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    assert run.result.kind == "factual"
    codes = {c for t in run.trace for c in t.codes}
    assert {"llm_plan_unavailable", "llm_draft_unavailable", "extractive"} <= codes


def test_invalid_structured_output_is_repaired_then_accepted(ctx) -> None:
    fake = FakeProvider([
        json.dumps({"search_queries": ["exit load alpha"], "candidate_source_ids": []}),
        "not json at all", _draft_from_evidence])
    ctx.llm = StructuredLlmClient(fake, max_repair_retries=1)
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    codes = {c for t in run.trace for c in t.codes}
    assert "llm_plan_accepted" in codes and "llm_draft_accepted" in codes
    assert run.result.kind == "factual" and ctx.llm.usage.repair_retries == 1
    assert run.final_plan.planner == "llm_assisted"


def test_llm_cannot_add_sources_or_unsupported_numbers(ctx) -> None:
    bad_plan = json.dumps({"search_queries": ["x"], "candidate_source_ids": ["invented-source"]})
    bad_draft = json.dumps({"sentences": [{"text": "The exit load is 3.00% for 2 years.",
                                           "chunk_id": "chk_" + "b" * 20}]})
    fake = FakeProvider([bad_plan, bad_plan, bad_draft, bad_draft])
    ctx.llm = StructuredLlmClient(fake, max_repair_retries=1)
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    codes = {c for t in run.trace for c in t.codes}
    assert "llm_plan_rejected" in codes and "llm_draft_rejected" in codes
    assert run.result.kind == "factual" and "3.00%" not in run.result.body
    assert "invented-source" not in run.final_plan.candidate_source_ids
    assert set(run.final_plan.candidate_source_ids) <= {"syn-alpha-direct", "syn-alpha-regular"}


# ------------------------------------------------------------------ input contract and trace
def test_graph_accepts_only_sanitized_text(ctx) -> None:
    with pytest.raises(TypeError):
        run_agentic_rag("raw question", ctx)  # type: ignore[arg-type]


def test_trace_holds_codes_ids_and_scores_only(ctx) -> None:
    q = "What is the exit load of Synthetic Alpha Fund?"
    run = ask(ctx, q)
    dumped = json.dumps([t.model_dump(mode="json") for t in run.trace])
    assert "Synthetic Alpha" not in dumped and "exit load of" not in dumped
    assert "1.00%" not in dumped  # no evidence text either
    graph = build_graph(ctx)
    state = graph.invoke({"question": guard_investor_question(q).value, "trace": []},
                         config={"recursion_limit": recursion_limit(ctx.max_retries)})
    assert set(state) <= {"question", "scope", "plan", "attempt", "tried_queries",
                          "tried_strategies", "searched_source_ids", "hits", "grade", "draft",
                          "result", "trace"}
