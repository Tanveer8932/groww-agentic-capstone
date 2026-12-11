"""The multi-agent investor-response LangGraph workflow (Phase 4).

    intake → orchestrate ─┬─(rag)──────────▶ rag_agent ──┐
                          ├─(refuse)───────▶ refuse ─────┤
                          ├─(clarify)──────▶ clarify ────┤
                          └─(unsupported /             ──┤
                             unavailable)──▶ unsupported ┘
                                                         ▼
                ┌──────────────────────────────────── review ──(pass)──────────────▶ finalize → END
                │                                        │
                │ (revise, ≤ 1 reviewer revision,        ├─(refuse)────────▶ refuse ─▶ review
                │  retrieval + provider budget left)     ├─(clarification)─▶ clarify ─▶ review
                └──────── regenerate ◀───────────────────┤
                          (→ rag_agent)                  └─(insufficient / revise exhausted /
                                                            second failure)──▶ fallback ─▶ review

Three agents with separate responsibilities:

* **Orchestrator** (:mod:`investor.orchestrator`) — classification, scope, routing.
* **Agentic RAG agent** (:mod:`rag.graph`, the Phase 3 subgraph, unchanged in behaviour) — produces
  an *unapproved* candidate.
* **Compliance reviewer** (:mod:`compliance.reviewer`) — independent verdict on every candidate,
  including code-owned refusals, clarifications, and fallbacks.

No agent approves its own output: every terminal result is a draft awaiting human review.

Budgets are global per question: at most ``1 + max_retries`` retrievals across *all* RAG runs, at
most ``MAX_REVIEWER_REVISIONS`` (1) reviewer-driven regenerations, and one shared LLM client whose
request budget covers every agent. After a failed review the graph can only reach code-owned
outcomes (refusal, clarification, fallback), and the review of a code-owned outcome never loops: a
failed code-owned review ends in the minimal fallback. A LangGraph recursion limit is the backstop.

Every node update passes :func:`guard_agent_state`. State holds codes, IDs, counts, scores, the
sanitized question, and evidence-verbatim or code-owned candidate text — never prompts, provider
payloads, raw model output, or reasoning. No checkpointer is used: a crashed run is re-executed
from the start by the queue's lease recovery (processing is idempotent and atomic).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from langgraph.graph import END, START, StateGraph

from groww_capstone.compliance.reviewer import ReviewContext, ReviewInput, review
from groww_capstone.investor.candidates import (
    clarification_candidate,
    fallback_candidate,
    refusal_candidate,
)
from groww_capstone.investor.models import (
    MAX_REVIEW_ROUNDS,
    MAX_REVIEWER_REVISIONS,
    InvestorGraphState,
    InvestorRoute,
    InvestorRun,
    InvestorStage,
    OrchestratorDecision,
    ReviewerResult,
    StageEvent,
)
from groww_capstone.investor.orchestrator import orchestrate
from groww_capstone.llm.client import StructuredLlmClient
from groww_capstone.models.common import ID_PATTERN
from groww_capstone.models.enums import FactTopic, QuestionIntent, ReviewerVerdict
from groww_capstone.privacy.guards import (
    SanitizedText,
    guard_agent_state,
    guard_investor_question,
)
from groww_capstone.rag.graph import RagContext, RagRunOptions, run_agentic_rag
from groww_capstone.rag.models import RAG_RESULT_ADAPTER, FactualDraftCandidate
from groww_capstone.rag.scope import ScopeCategory
from groww_capstone.timeutils import utc_now

_QID = re.compile(ID_PATTERN)


@dataclass
class InvestorContext:
    rag: RagContext
    max_reviewer_revisions: int = MAX_REVIEWER_REVISIONS
    llm: StructuredLlmClient | None = None  # one shared, budgeted client for all agents
    now: Callable[[], datetime] = utc_now
    use_llm_reviewer: bool = True

    @property
    def retrieval_budget(self) -> int:
        """Total retrievals allowed per question across every RAG run (1 + retries)."""
        return 1 + self.rag.max_retries


@dataclass
class _Budget:
    used_retrievals: int = 0
    reviewer_revisions: int = 0
    errors: list[str] = field(default_factory=list)


def _ev(stage: InvestorStage, decision: str, state: InvestorGraphState | None = None,
        **kw: Any) -> dict[str, Any]:
    s = state or {}
    return StageEvent(stage=stage, decision=decision,
                      retrieval_attempts=s.get("retrieval_attempts", 0),
                      reviewer_revisions=s.get("reviewer_revisions", 0),
                      llm_requests=s.get("llm_requests", 0), **kw).model_dump(mode="json")


def _guarded(fn: Callable[[InvestorGraphState], dict[str, Any]]
             ) -> Callable[[InvestorGraphState], dict[str, Any]]:
    def node(state: InvestorGraphState) -> dict[str, Any]:
        return guard_agent_state(fn(state))  # privacy validation before every state transition
    node.__name__ = fn.__name__
    return node


def recursion_limit() -> int:
    """Longest path: intake, orchestrate, rag, review, regenerate, rag, review, fallback, review,
    finalize = 10 nodes; doubled as a hard backstop."""
    return 20


def build_investor_graph(ctx: InvestorContext):  # type: ignore[no-untyped-def]
    reg = ctx.rag.registry

    def meta() -> dict[str, dict[str, Any]]:
        return ctx.rag.source_meta

    def llm_used() -> int:
        return ctx.llm.usage.requests if ctx.llm is not None else 0

    def decision_of(state: InvestorGraphState) -> OrchestratorDecision:
        return OrchestratorDecision.model_validate(state["decision"])

    # ------------------------------------------------------------------ nodes
    def intake(state: InvestorGraphState) -> dict[str, Any]:
        if not _QID.match(state.get("question_id", "")):
            raise ValueError("invalid question id")
        return {"retrieval_attempts": 0, "reviewer_revisions": 0, "llm_requests": 0,
                "reviews": [], "error_codes": [], "evidence_chunk_ids": [],
                "searched_source_ids": [], "fallback_reason": None, "terminal": None,
                "canonical_lookups": [],
                "trace": [_ev(InvestorStage.INTAKE, "accepted")]}

    def orchestrate_node(state: InvestorGraphState) -> dict[str, Any]:
        sanitized = guard_investor_question(state["question"])  # re-validated, idempotent
        d = orchestrate(sanitized, reg, knowledge_available=ctx.rag.index is not None
                        and ctx.rag.retriever is not None, llm=ctx.llm)
        out = {"decision": d.model_dump(mode="json"), "llm_requests": llm_used()}
        out["trace"] = [_ev(InvestorStage.ORCHESTRATE, d.route.value, {**state, **out},
                            codes=[d.reason_code, d.topic.value, d.facet,
                                   f"llm_hint_{d.llm_topic_hint}"])]
        if d.route in (InvestorRoute.UNSUPPORTED, InvestorRoute.UNAVAILABLE):
            out["fallback_reason"] = d.reason_code
        return out

    def rag_agent(state: InvestorGraphState) -> dict[str, Any]:
        d = decision_of(state)
        used = state.get("retrieval_attempts", 0)
        remaining = ctx.retrieval_budget - used
        regenerating = state.get("reviewer_revisions", 0) > 0
        if remaining < 1:
            return {"fallback_reason": "retrieval_budget_exhausted",
                    "trace": [_ev(InvestorStage.RAG_AGENT, "budget_exhausted", state)]}
        options = RagRunOptions(max_retries=remaining - 1)
        if regenerating:  # a regeneration always uses fresh retrieval (allow_canonical=False)
            last = ReviewerResult.model_validate(state["reviews"][-1])
            options = RagRunOptions(
                max_retries=remaining - 1,
                topic_override=d.topic if d.topic is not FactTopic.GENERAL else None,
                exclude_chunk_ids=frozenset(last.rejected_chunk_ids),
                deterministic_only=True,  # the rejected draft may have come from the LLM
                allow_canonical=False,
            )
        rag_ctx = ctx.rag if ctx.llm is None else _with_llm(ctx.rag, ctx.llm)
        run = run_agentic_rag(guard_investor_question(state["question"]), rag_ctx, options)
        attempts = used + run.retrieval_attempts
        reused = bool(run.canonical and run.canonical.get("decision") == "accepted")
        lookups = list(state.get("canonical_lookups", []))
        if run.canonical is not None:
            lookups.append({**run.canonical, "fresh_retrievals": run.retrieval_attempts})
        canonical_codes = [c for t in run.trace if t.stage.value == "canonical_lookup"
                           for c in t.codes]
        out: dict[str, Any] = {
            "candidate": run.result.model_dump(mode="json"),
            "candidate_origin": "canonical_reuse" if reused else "rag_agent",
            "canonical_lookups": lookups,
            "retrieval_plan": run.final_plan.model_dump(mode="json") if run.final_plan else None,
            "evidence_chunk_ids": run.evidence_chunk_ids,
            "searched_source_ids": sorted(set(state.get("searched_source_ids", []))
                                          | set(run.searched_source_ids)),
            "retrieval_attempts": attempts, "llm_requests": llm_used(),
        }
        out["trace"] = [_ev(InvestorStage.RAG_AGENT, run.result.kind, {**state, **out},
                            codes=["regeneration" if regenerating else "first_pass",
                                   *canonical_codes,
                                   *[t.decision for t in run.trace if t.stage.value in (
                                       "grade", "validate", "finalize")]][:12],
                            source_ids=run.searched_source_ids[:12],
                            chunk_ids=run.evidence_chunk_ids[:6])]
        return out

    def refuse(state: InvestorGraphState) -> dict[str, Any]:
        d = decision_of(state)
        category = ScopeCategory(d.category)
        if d.route is not InvestorRoute.REFUSE:
            # reviewer-requested refusal for a question the orchestrator routed elsewhere
            category = ScopeCategory.ADVICE if d.intent is QuestionIntent.FACTUAL else category
        cand = refusal_candidate(category, d.intent, d.reason_code, d.topic, reg, meta())
        return {"candidate": cand.model_dump(mode="json"), "candidate_origin": "code_owned",
                "trace": [_ev(InvestorStage.REFUSE, category.value, state)]}

    def clarify(state: InvestorGraphState) -> dict[str, Any]:
        d = decision_of(state)
        reason = d.reason_code if d.route is InvestorRoute.CLARIFY else (
            "plan_not_named" if d.plan_required and d.plan is None else "scheme_not_named")
        cand = clarification_candidate(reason, d.scheme_ids, reg)
        return {"candidate": cand.model_dump(mode="json"), "candidate_origin": "code_owned",
                "trace": [_ev(InvestorStage.CLARIFY, reason, state)]}

    def fallback(state: InvestorGraphState) -> dict[str, Any]:
        d = decision_of(state)
        reason = state.get("fallback_reason") or "review_failed"
        # An unsupported topic (e.g. tax) gets no educational link chosen for a nearby topic.
        link_topic = (FactTopic.GENERAL if reason.startswith("unsupported_")
                      or reason == "knowledge_unavailable" else d.topic)
        cand = fallback_candidate(reason, state.get("searched_source_ids", []), link_topic,
                                  state.get("retrieval_attempts", 0), reg, meta())
        stage = (InvestorStage.UNSUPPORTED if d.route in (
            InvestorRoute.UNSUPPORTED, InvestorRoute.UNAVAILABLE) and not state.get("reviews")
            else InvestorStage.FALLBACK)
        return {"candidate": cand.model_dump(mode="json"), "candidate_origin": "code_owned",
                "trace": [_ev(stage, reason, state)]}

    def review_node(state: InvestorGraphState) -> dict[str, Any]:
        d = decision_of(state)
        candidate = RAG_RESULT_ADAPTER.validate_python(state["candidate"])
        rctx = ReviewContext(registry=reg, source_meta=meta(), chunk=_chunk_lookup(ctx.rag),
                             now=ctx.now(), freshness_days=ctx.rag.freshness_days,
                             llm=ctx.llm if ctx.use_llm_reviewer else None)
        result = review(ReviewInput(question=state["question"], decision=d, candidate=candidate,
                                    evidence_chunk_ids=state.get("evidence_chunk_ids", []),
                                    searched_source_ids=state.get("searched_source_ids", [])),
                        rctx)
        reviews = [*state.get("reviews", []), result.model_dump(mode="json")]
        out = {"reviews": reviews, "llm_requests": llm_used()}
        out["trace"] = [_ev(InvestorStage.REVIEW, result.verdict.value, {**state, **out},
                            codes=result.blocking_codes[:12] or ["no_blocking_findings"],
                            chunk_ids=result.evidence_refs[:6])]
        return out

    def regenerate(state: InvestorGraphState) -> dict[str, Any]:
        n = state.get("reviewer_revisions", 0) + 1
        last = ReviewerResult.model_validate(state["reviews"][-1])
        return {"reviewer_revisions": n,
                "trace": [_ev(InvestorStage.REGENERATE, "requested",
                              {**state, "reviewer_revisions": n},
                              codes=last.remediation[:12],
                              chunk_ids=last.rejected_chunk_ids[:6])]}

    def finalize(state: InvestorGraphState) -> dict[str, Any]:
        last = ReviewerResult.model_validate(state["reviews"][-1])
        return {"terminal": state["candidate"],
                "trace": [_ev(InvestorStage.FINALIZE, state["candidate"]["kind"], state,
                              codes=[f"verdict_{last.verdict.value}", "awaiting_human_review"])]}

    # ------------------------------------------------------------------ routing
    def route_from_orchestrator(state: InvestorGraphState) -> str:
        route = InvestorRoute(state["decision"]["route"])
        return {InvestorRoute.RAG: "rag_agent", InvestorRoute.REFUSE: "refuse",
                InvestorRoute.CLARIFY: "clarify"}.get(route, "fallback")

    def route_after_rag(state: InvestorGraphState) -> str:
        exhausted = state.get("fallback_reason") == "retrieval_budget_exhausted"
        return "fallback" if exhausted else "review"

    def route_after_review(state: InvestorGraphState) -> str:
        last = ReviewerResult.model_validate(state["reviews"][-1])
        rounds = len(state["reviews"])
        code_owned = state.get("candidate_origin") == "code_owned"
        if last.verdict is ReviewerVerdict.PASS:
            return "finalize"
        if code_owned and rounds > 1 or rounds >= MAX_REVIEW_ROUNDS:
            # a failed review of a code-owned outcome after an earlier failure: stop now
            return "finalize_fallback"
        if state.get("candidate_origin") == "canonical_reuse" and last.verdict not in (
                ReviewerVerdict.REFUSE, ReviewerVerdict.CLARIFICATION_REQUIRED) and (
                state.get("reviewer_revisions", 0) < ctx.max_reviewer_revisions
                and state.get("retrieval_attempts", 0) < ctx.retrieval_budget):
            # a canonical-derived draft that fails independent review falls back to the normal
            # fresh-retrieval workflow (never straight to a refusal or fallback)
            return "regenerate"
        if last.verdict is ReviewerVerdict.REVISE:
            can_retry = (not code_owned
                         and state.get("reviewer_revisions", 0) < ctx.max_reviewer_revisions
                         and state.get("retrieval_attempts", 0) < ctx.retrieval_budget)
            return "regenerate" if can_retry else "fallback"
        if last.verdict is ReviewerVerdict.REFUSE:
            return "refuse"
        if last.verdict is ReviewerVerdict.CLARIFICATION_REQUIRED:
            return "clarify"
        return "fallback"

    def finalize_fallback(state: InvestorGraphState) -> dict[str, Any]:
        """Last resort after a failed review of a code-owned outcome: the minimal fallback,
        with no documents claimed and no link, finalised without another review loop."""
        d = decision_of(state)
        cand = fallback_candidate("review_failed", state.get("searched_source_ids", []),
                                  FactTopic.GENERAL, state.get("retrieval_attempts", 0), reg, {})
        return {"candidate": cand.model_dump(mode="json"), "candidate_origin": "code_owned",
                "terminal": cand.model_dump(mode="json"),
                "error_codes": [*state.get("error_codes", []), "terminal_review_failed"],
                "trace": [_ev(InvestorStage.FINALIZE, "insufficient_evidence", state,
                              codes=["terminal_review_failed", d.route.value])]}

    g = StateGraph(InvestorGraphState)
    for name, fn in [("intake", intake), ("orchestrate", orchestrate_node),
                     ("rag_agent", rag_agent), ("refuse", refuse), ("clarify", clarify),
                     ("fallback", fallback), ("review", review_node),
                     ("regenerate", regenerate), ("finalize", finalize),
                     ("finalize_fallback", finalize_fallback)]:
        g.add_node(name, _guarded(fn))
    g.add_edge(START, "intake")
    g.add_edge("intake", "orchestrate")
    g.add_conditional_edges("orchestrate", route_from_orchestrator,
                            {"rag_agent": "rag_agent", "refuse": "refuse", "clarify": "clarify",
                             "fallback": "fallback"})
    g.add_conditional_edges("rag_agent", route_after_rag,
                            {"review": "review", "fallback": "fallback"})
    for n in ("refuse", "clarify", "fallback"):
        g.add_edge(n, "review")
    g.add_conditional_edges("review", route_after_review,
                            {"finalize": "finalize", "regenerate": "regenerate",
                             "refuse": "refuse", "clarify": "clarify", "fallback": "fallback",
                             "finalize_fallback": "finalize_fallback"})
    g.add_edge("regenerate", "rag_agent")
    g.add_edge("finalize", END)
    g.add_edge("finalize_fallback", END)
    return g.compile()


def _chunk_lookup(rag: RagContext) -> Callable[[str], Any]:
    index = rag.index
    return (lambda cid: index.by_id(cid)) if index is not None else (lambda cid: None)


def _with_llm(rag: RagContext, llm: StructuredLlmClient) -> RagContext:
    from dataclasses import replace

    return rag if rag.llm is llm else replace(rag, llm=llm)


def run_investor_graph(question_id: str, question: SanitizedText,
                       ctx: InvestorContext) -> InvestorRun:
    """Run the three-agent workflow on one sanitized question. Returns an unapproved result."""
    if not isinstance(question, SanitizedText):
        raise TypeError("the investor graph accepts only SanitizedText from a privacy guard")
    graph = build_investor_graph(ctx)
    initial = guard_agent_state({"question_id": question_id, "question": question.value,
                                 "trace": []})
    final = graph.invoke(initial, config={"recursion_limit": recursion_limit()})
    terminal = RAG_RESULT_ADAPTER.validate_python(final["terminal"])
    reviews = [ReviewerResult.model_validate(r) for r in final["reviews"]]
    return InvestorRun(
        question_id=question_id, decision=OrchestratorDecision.model_validate(final["decision"]),
        terminal=terminal, reviews=reviews[-MAX_REVIEW_ROUNDS:],
        retrieval_attempts=final.get("retrieval_attempts", 0),
        reviewer_revisions=final.get("reviewer_revisions", 0),
        llm_requests=final.get("llm_requests", 0),
        evidence_chunk_ids=final.get("evidence_chunk_ids", []) if isinstance(
            terminal, FactualDraftCandidate) else [],
        searched_source_ids=final.get("searched_source_ids", []),
        error_codes=final.get("error_codes", []),
        trace=[StageEvent.model_validate(t) for t in final.get("trace", [])],
        generation=_generation(final),
        canonical_lookups=final.get("canonical_lookups", []),
    )


def _generation(final: dict[str, Any]) -> str:
    origin = final.get("candidate_origin")
    if origin == "canonical_reuse":
        return "canonical_reuse"
    if origin != "rag_agent":
        return "code_owned"
    return "rag_agent"
