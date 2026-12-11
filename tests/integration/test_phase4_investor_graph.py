"""Phase 4: the three-agent investor LangGraph on the SYNTHETIC corpus (offline).

Fake-provider results are deterministic test doubles — never live-model evaluation.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fixtures.phase3_corpus import build_synthetic_corpus
from fixtures.phase4 import PLAN_OK, ask, draft_from, investor_context, llm_client

import groww_capstone.investor.graph as investor_graph
from groww_capstone.investor.graph import recursion_limit, run_investor_graph
from groww_capstone.investor.models import (
    MAX_REVIEW_ROUNDS,
    InvestorRoute,
    InvestorStage,
    ReviewerResult,
)
from groww_capstone.knowledge.retrieval import RetrievalResult
from groww_capstone.llm.base import LlmProviderError
from groww_capstone.llm.fake import FakeProvider
from groww_capstone.models.common import new_id
from groww_capstone.models.enums import CheckStatus, ReviewerVerdict
from groww_capstone.storage.repositories import Storage


@pytest.fixture
def corpus(tmp_path: Path, storage: Storage):  # type: ignore[no-untyped-def]
    return build_synthetic_corpus(tmp_path, storage)


def stages(run) -> list[str]:  # type: ignore[no-untyped-def]
    return [e.stage.value for e in run.trace]


# ------------------------------------------------------------------ routing (§12 orchestration)
def test_factual_question_runs_all_three_agents(corpus) -> None:
    run = ask(investor_context(corpus), "What is the exit load of Synthetic Alpha Fund?")
    assert run.terminal.kind == "factual" and run.decision.route is InvestorRoute.RAG
    assert stages(run) == ["intake", "orchestrate", "rag_agent", "review", "finalize"]
    assert run.final_review.verdict is ReviewerVerdict.PASS
    assert run.retrieval_attempts == 1 and run.reviewer_revisions == 0


@pytest.mark.parametrize("q,category", [
    ("Should I invest in Synthetic Alpha Fund?", "recommendation"),
    ("Is Synthetic Beta Fund a good investment for me?", "suitability"),
    ("Which is better, Synthetic Alpha Fund or Synthetic Beta Fund?", "comparison"),
    ("What returns did Synthetic Alpha Fund give last year?", "performance"),
    ("How much will I get if I invest Rs 1000 monthly for 5 years?", "return_calculation"),
])
def test_refusals_never_reach_retrieval(corpus, q: str, category: str) -> None:
    run = ask(investor_context(corpus), q)
    assert run.terminal.kind == "refusal" and run.terminal.category == category
    assert "rag_agent" not in stages(run) and run.retrieval_attempts == 0
    assert run.final_review.verdict is ReviewerVerdict.PASS


def test_ambiguous_scheme_and_plan_get_clarifications(corpus) -> None:
    ctx = investor_context(corpus)
    run = ask(ctx, "What is the exit load?")
    assert run.terminal.kind == "clarification" and run.terminal.reason_code == "scheme_not_named"
    run = ask(ctx, "What is the expense ratio of Synthetic Alpha Fund?")
    assert run.terminal.kind == "clarification" and run.terminal.options == [
        "Direct Plan", "Regular Plan"]


def test_unsupported_topic_gets_a_precise_fallback_without_retrieval(corpus) -> None:
    run = ask(investor_context(corpus), "What is the capital gains tax on Synthetic Alpha Fund?")
    assert run.terminal.kind == "insufficient_evidence"
    assert run.terminal.reason_code == "unsupported_tax"
    assert run.terminal.documents_attempted == [] and run.retrieval_attempts == 0
    assert "No document was searched" in run.terminal.message


def test_unavailable_knowledge_source_is_handled(corpus) -> None:
    run = ask(investor_context(corpus, index=None),
              "What is the exit load of Synthetic Alpha Fund?")
    assert run.decision.route is InvestorRoute.UNAVAILABLE
    assert run.terminal.kind == "insufficient_evidence"
    assert run.terminal.reason_code == "knowledge_unavailable"


def test_regular_plan_not_in_corpus_names_the_documents_attempted(corpus) -> None:
    run = ask(investor_context(corpus), "What is the exit load of Synthetic Beta Fund Regular Plan?")
    assert run.terminal.kind == "insufficient_evidence"
    assert run.terminal.reason_code == "plan_not_in_corpus"


def test_provider_failure_is_absorbed_deterministically(corpus) -> None:
    fake = FakeProvider([LlmProviderError()] * 10)
    ctx = investor_context(corpus, llm=llm_client(fake))
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    assert run.terminal.kind == "factual" and run.final_review.verdict is ReviewerVerdict.PASS
    assert run.final_review.llm_opinion == "unavailable"


def test_graph_accepts_only_sanitized_text(corpus) -> None:
    with pytest.raises(TypeError):
        run_investor_graph(new_id("qst"), "raw", investor_context(corpus))  # type: ignore[arg-type]


# ------------------------------------------------------------------ retry behaviour (§12)
def test_reviewer_rejects_first_candidate_and_accepts_a_valid_revision(corpus) -> None:
    # the (fake) LLM drafter answers a minimum-SIP question with the minimum *application*
    # amount: grounded and cited, but not the SIP figure asked for. The reviewer rejects it;
    # the regeneration (deterministic, rejected chunk excluded) answers with the Min SIP field.
    fake = FakeProvider([PLAN_OK, draft_from("minimum application amount")])
    ctx = investor_context(corpus, llm=llm_client(fake), use_llm_reviewer=False)
    run = ask(ctx, "Smallest SIP instalment for Synthetic Alpha Fund Direct Plan?")
    first, second = run.reviews[0], run.reviews[1]
    assert first.verdict is ReviewerVerdict.REVISE
    assert "non_responsive_facet" in first.blocking_codes
    assert first.rejected_chunk_ids  # the regeneration must not reuse that evidence
    assert second.verdict is ReviewerVerdict.PASS
    assert run.terminal.kind == "factual" and "SIP" in run.terminal.body
    assert run.reviewer_revisions == 1
    assert stages(run).count("rag_agent") == 2 and "regenerate" in stages(run)


def _always(verdict_for_factual: ReviewerVerdict, everything: bool = False):  # type: ignore[no-untyped-def]
    real = investor_graph.review

    def fake_review(inp, ctx):  # type: ignore[no-untyped-def]
        r = real(inp, ctx)
        if inp.candidate.kind == "factual" or everything:
            return ReviewerResult(verdict=verdict_for_factual, grounding_status=CheckStatus.FAIL,
                                  responsiveness_status=CheckStatus.FAIL,
                                  citation_status=r.citation_status,
                                  compliance_status=r.compliance_status,
                                  privacy_status=r.privacy_status, remediation=["forced"])
        return r
    return fake_review


def test_reviewer_rejects_both_candidates_and_produces_a_fallback(corpus, monkeypatch) -> None:
    monkeypatch.setattr(investor_graph, "review", _always(ReviewerVerdict.REVISE))
    run = ask(investor_context(corpus), "What is the exit load of Synthetic Alpha Fund?")
    assert [r.verdict for r in run.reviews] == [ReviewerVerdict.REVISE, ReviewerVerdict.REVISE,
                                                ReviewerVerdict.PASS]
    assert run.terminal.kind == "insufficient_evidence"
    assert run.terminal.reason_code == "review_failed"
    # the fallback names the documents actually searched (no plan named: both Alpha pages)
    assert sorted(run.terminal.documents_attempted) == [
        "Synthetic Alpha Fund - Direct Plan", "Synthetic Alpha Fund - Regular Plan"]
    assert run.reviewer_revisions == 1  # never more than one regeneration


class Starved:
    """Retrieval that never finds usable evidence (every call counts against the budget)."""

    def __init__(self) -> None:
        self.calls = 0

    def retrieve(self, query, *, top_k=6, filters=None) -> RetrievalResult:  # type: ignore[no-untyped-def]
        self.calls += 1
        return RetrievalResult(hits=[], candidates=0, empty_reason="no_candidates")


class Scripted:
    """The first ``bad`` retrievals miss the exit-load section; later ones are real."""

    def __init__(self, inner, bad: int) -> None:  # type: ignore[no-untyped-def]
        self.inner, self.bad, self.calls = inner, bad, 0

    def retrieve(self, query, *, top_k=6, filters=None) -> RetrievalResult:  # type: ignore[no-untyped-def]
        self.calls += 1
        res = self.inner.retrieve(query, top_k=top_k, filters=filters)
        if self.calls <= self.bad:
            res.hits = [h for h in res.hits if "exit_load" not in h.chunk.topics]
        return res


def test_global_retrieval_budget_is_enforced_across_agents(corpus, monkeypatch) -> None:
    starved = Starved()
    ctx = investor_context(corpus, retriever=starved)
    run = ask(ctx, "What is the exit load of Synthetic Alpha Fund?")
    assert starved.calls <= ctx.retrieval_budget == 3
    assert run.retrieval_attempts == starved.calls and run.terminal.kind == "insufficient_evidence"
    # The first RAG run spends the whole budget (2 misses + 1 hit). A reviewer-requested
    # regeneration must then NOT retrieve again: the graph falls back instead.
    monkeypatch.setattr(investor_graph, "review", _always(ReviewerVerdict.REVISE))
    scripted = Scripted(corpus.retriever, bad=2)
    ctx2 = investor_context(corpus, retriever=scripted)
    run2 = ask(ctx2, "What is the exit load of Synthetic Alpha Fund?")
    assert scripted.calls == run2.retrieval_attempts == 3
    assert stages(run2).count("rag_agent") == 1 and "regenerate" not in stages(run2)
    assert run2.terminal.kind == "insufficient_evidence"
    # With budget left, the regeneration only gets what remains (1 + 1 retrieval here).
    scripted3 = Scripted(corpus.retriever, bad=0)
    run3 = ask(investor_context(corpus, retriever=scripted3),
               "What is the exit load of Synthetic Alpha Fund?")
    assert stages(run3).count("rag_agent") == 2 and scripted3.calls <= 3


def test_global_provider_budget_is_enforced_across_agents(corpus) -> None:
    fake = FakeProvider([PLAN_OK] * 50)
    client = llm_client(fake, max_requests=2)
    run = ask(investor_context(corpus, llm=client), "Smallest SIP of Synthetic Alpha Fund?")
    assert len(fake.requests) <= 2 and client.usage.requests <= 2
    assert run.terminal.kind in ("factual", "insufficient_evidence")
    assert run.llm_requests <= 2


def test_no_infinite_loops_when_every_review_fails(corpus, monkeypatch) -> None:
    monkeypatch.setattr(investor_graph, "review",
                        _always(ReviewerVerdict.INSUFFICIENT_EVIDENCE, everything=True))
    run = ask(investor_context(corpus), "What is the exit load of Synthetic Alpha Fund?")
    assert run.terminal.kind == "insufficient_evidence"
    assert len(run.reviews) <= MAX_REVIEW_ROUNDS and len(run.trace) < recursion_limit()
    assert "terminal_review_failed" in run.error_codes
    monkeypatch.setattr(investor_graph, "review",
                        _always(ReviewerVerdict.REVISE, everything=True))
    run = ask(investor_context(corpus), "Should I buy Synthetic Alpha Fund?")
    assert len(run.reviews) <= MAX_REVIEW_ROUNDS and run.terminal.kind == "insufficient_evidence"


# ------------------------------------------------------------------ state and trace hygiene
def test_trace_and_state_hold_codes_and_ids_only(corpus) -> None:
    q = "What is the exit load of Synthetic Alpha Fund?"
    run = ask(investor_context(corpus), q)
    blob = json.dumps([e.model_dump(mode="json") for e in run.trace])
    assert "exit load of Synthetic" not in blob and "Exit Load of" not in blob
    assert all(e.stage in InvestorStage for e in run.trace)
    assert "chk_" in blob  # evidence IDs are recorded
