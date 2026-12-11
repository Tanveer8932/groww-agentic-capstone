"""Agentic RAG as a bounded LangGraph subgraph (Phase 3).

    intake → scope_check ─(refuse/clarify)──────────────────────────────────────────▶ END
                 │ answer
                 ▼
           plan_retrieval ─(unsupported)──▶ END
                 ▼
           canonical_lookup ─(approved, current, applicable explainer: reuse)──▶ END
                 │ (no candidate / reuse rejected: fresh retrieval required)
                 ▼
           select_sources ─(no verified candidate)──▶ END
                 ▼
     ┌──▶ retrieve → grade ─(sufficient)──▶ draft → validate ─(ok)──▶ finalize → END
     │                 │                                   └(fail)─▶ fallback → END
     │                 ├(retry budget left + new strategy)──▶ refine ─┐
     │                 └(exhausted / terminal / contradictory)──▶ fallback → END
     └──────────────────────────────────────────────────────────────┘

Decision-making is real: the graph chooses between refusing, clarifying, retrying with a revised
strategy, drafting, or falling back, based on deterministic scope rules and evidence grades.

* **Bounded**: at most ``1 + MAX_RETRIEVAL_RETRIES`` retrievals; a refinement must produce a new
  query; LangGraph's recursion limit is set from the retry budget as a hard backstop.
* **Privacy**: the graph accepts only :class:`SanitizedText`; every node update passes
  :func:`guard_agent_state` before it enters state. State and trace hold IDs, codes, and scores —
  never prompts, model output, or reasoning.
* **No checkpointer** is used in Phase 3 (no persisted graph state).
"""

from __future__ import annotations

import operator
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from groww_capstone.knowledge.index import LoadedIndex
from groww_capstone.knowledge.retrieval import HybridRetriever, RetrievalFilter
from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.llm.client import StructuredLlmClient
from groww_capstone.models.enums import FactTopic, PlanType
from groww_capstone.privacy.guards import SanitizedText, guard_agent_state
from groww_capstone.rag.canonical import CanonicalExplainerLookup, NoCanonicalExplainers, topic_key
from groww_capstone.rag.canonical_reuse import CanonicalReuse, ReuseEnvironment, ReuseRequest
from groww_capstone.rag.drafting import extractive_draft, llm_draft
from groww_capstone.rag.grading import grade_evidence
from groww_capstone.rag.grounding import validate_factual_draft
from groww_capstone.rag.messages import (
    CLARIFICATIONS,
    EDUCATIONAL_LINKS,
    REFUSALS,
    fallback_message,
)
from groww_capstone.rag.models import (
    RAG_RESULT_ADAPTER,
    CanonicalMatchResult,
    ClaimEvidence,
    ClarificationResult,
    EvidenceRef,
    FactualDraftCandidate,
    InsufficientEvidenceResult,
    RagRun,
    RefusalResult,
    RetrievalPlan,
    RetryStrategy,
    TraceEvent,
    TraceStage,
)
from groww_capstone.rag.planner import (
    PlanValidationError,
    deterministic_plan,
    llm_assisted_plan,
    refine,
    unsupported_plan_reason,
    validate_plan,
)
from groww_capstone.rag.scope import Route, ScopeCategory, classify_scope
from groww_capstone.rag.topics import factual_facet
from groww_capstone.timeutils import parse_utc, to_ist, utc_now


@dataclass
class RagContext:
    registry: SourceRegistry
    index: LoadedIndex | None
    retriever: HybridRetriever | None
    min_score: float = 0.5
    top_k: int = 6
    max_retries: int = 2
    freshness_days: int = 30
    canonical: CanonicalExplainerLookup = field(default_factory=NoCanonicalExplainers)
    #: Phase 6: validated reuse of approved canonical explainers (None = Phase 3 lookup only).
    canonical_reuse: CanonicalReuse | None = None
    llm: StructuredLlmClient | None = None
    now: Callable[[], datetime] = utc_now

    @property
    def source_meta(self) -> dict[str, dict[str, Any]]:
        if self.index is None:
            return {}
        return {s["source_id"]: s for s in self.index.manifest["sources"]}

    @property
    def verified_ids(self) -> frozenset[str]:
        return frozenset(sid for sid, m in self.source_meta.items()
                         if m.get("verification_status") == "verified")


@dataclass(frozen=True)
class RagRunOptions:
    """Phase 4: how the investor graph re-invokes the subgraph (all optional).

    * ``max_retries`` — the retries left in the *global* retrieval budget (never more than the
      context's own limit), so a reviewer-driven regeneration cannot multiply attempts.
    * ``topic_override`` — retrieve and draft for this topic (the orchestrator's requested topic).
    * ``exclude_chunk_ids`` — chunks the reviewer rejected; they are dropped from retrieval.
    * ``deterministic_only`` — skip the optional LLM planner/drafter for this run.
    """

    max_retries: int | None = None
    topic_override: FactTopic | None = None
    exclude_chunk_ids: frozenset[str] = frozenset()
    deterministic_only: bool = False
    #: Phase 6: a reviewer-driven regeneration never re-offers the same canonical candidate.
    allow_canonical: bool = True


class RagState(TypedDict, total=False):
    question: str
    scope: dict[str, Any]
    plan: dict[str, Any]
    attempt: int
    tried_queries: list[str]
    tried_strategies: list[str]
    searched_source_ids: list[str]
    hits: list[dict[str, Any]]
    grade: dict[str, Any]
    draft: dict[str, Any]
    result: dict[str, Any]
    canonical: dict[str, Any]
    trace: Annotated[list[dict[str, Any]], operator.add]


def _ev(stage: TraceStage, decision: str, **kw: Any) -> dict[str, Any]:
    return TraceEvent(stage=stage, decision=decision, **kw).model_dump(mode="json")


def _guarded(fn: Callable[[RagState], dict[str, Any]]) -> Callable[[RagState], dict[str, Any]]:
    def node(state: RagState) -> dict[str, Any]:
        return guard_agent_state(fn(state))  # boundary 3 on every state update
    node.__name__ = fn.__name__
    return node


def _edu_link(ctx: RagContext, topic: FactTopic) -> EvidenceRef | None:
    meta = ctx.source_meta
    for sid in EDUCATIONAL_LINKS.get(topic, ()):
        m = meta.get(sid)
        src = ctx.registry.get(sid)
        if m and src and m.get("verification_status") == "verified":
            return EvidenceRef(source_id=sid, source_revision=m["revision"],
                               official_url=src.official_url, title=src.title)
    return None


def build_graph(ctx: RagContext, options: RagRunOptions | None = None):  # type: ignore[no-untyped-def]
    reg = ctx.registry
    opts = options or RagRunOptions()

    def decide(question: str):  # type: ignore[no-untyped-def]
        d = classify_scope(question, reg)
        if opts.topic_override is not None and d.route is Route.ANSWER and (
            d.primary_topic is not opts.topic_override
        ):
            rest = tuple(t for t in d.topics if t is not opts.topic_override)
            d = replace(d, topics=(opts.topic_override, *rest))
        return d

    def fallback_result(state: RagState, reason: str) -> dict[str, Any]:
        topic = FactTopic(state.get("plan", {}).get("topic", "general")) if state.get("plan") else (
            FactTopic(state["scope"]["topics"][0]) if state.get("scope", {}).get("topics")
            else FactTopic.GENERAL)
        searched = state.get("searched_source_ids", [])
        titles = [reg.get(s).title for s in searched if reg.get(s)]  # type: ignore[union-attr]
        link = _edu_link(ctx, topic)
        result = InsufficientEvidenceResult(
            reason_code=reason, message=fallback_message(reason, titles, link is not None),
            documents_attempted=titles, retrieval_attempts=min(state.get("attempt", 0), 4),
            educational_link=link, routing_note=f"insufficient_evidence:{reason}",
        )
        return {"result": result.model_dump(mode="json"),
                "trace": [_ev(TraceStage.FINALIZE, "insufficient_evidence", codes=[reason],
                              source_ids=searched, retry_count=max(0, state.get("attempt", 1) - 1))]}

    # ------------------------------------------------------------------ nodes
    def intake(state: RagState) -> dict[str, Any]:
        return {"attempt": 0, "tried_queries": [], "tried_strategies": [],
                "searched_source_ids": [], "trace": [_ev(TraceStage.INTAKE, "accepted")]}

    def scope_check(state: RagState) -> dict[str, Any]:
        d = decide(state["question"])
        scope = {"category": d.category.value, "route": d.route.value, "reason": d.reason_code,
                 "topics": [t.value for t in d.topics], "scheme_ids": list(d.scheme_ids),
                 "plan": d.plan.value if d.plan else None, "intent": d.intent.value}
        out: dict[str, Any] = {"scope": scope, "trace": [_ev(
            TraceStage.SCOPE, d.route.value, intent=d.intent, codes=[d.reason_code],
            source_ids=[])]}
        if d.route is Route.REFUSE:
            link = _edu_link(ctx, d.primary_topic)
            out["result"] = RefusalResult(
                category=d.category.value, intent=d.intent, message=REFUSALS[d.category],
                educational_link=link, routing_note=f"refused:{d.reason_code}",
            ).model_dump(mode="json")
        elif d.route is Route.CLARIFY:
            options = ([reg.scheme(s).display_name for s in d.scheme_ids if reg.scheme(s)]  # type: ignore[union-attr]
                       if d.reason_code == "multiple_schemes" else
                       ["Direct Plan", "Regular Plan"] if "plan" in d.reason_code else
                       [s.display_name for s in reg.schemes])
            out["result"] = ClarificationResult(
                reason_code=d.reason_code, message=CLARIFICATIONS[d.reason_code], options=options,
                routing_note=f"clarification:{d.reason_code}").model_dump(mode="json")
        return out

    def plan_retrieval(state: RagState) -> dict[str, Any]:
        d = decide(state["question"])  # deterministic: same decision as scope_check
        plan = deterministic_plan(state["question"], d, reg, ctx.verified_ids)
        codes = ["deterministic"]
        if ctx.llm is not None:
            plan, code = llm_assisted_plan(ctx.llm, state["question"], plan)
            codes.append(code)
        try:
            plan = validate_plan(plan, reg, ctx.verified_ids)
        except PlanValidationError:
            plan = validate_plan(deterministic_plan(state["question"], d, reg, ctx.verified_ids),
                                 reg, ctx.verified_ids)
            codes.append("plan_validation_failed_reverted")
        out: dict[str, Any] = {"plan": plan.model_dump(mode="json"), "trace": [_ev(
            TraceStage.PLAN, plan.strategy.value, intent=plan.intent, codes=codes,
            source_ids=plan.candidate_source_ids)]}
        reason = unsupported_plan_reason(d, plan, state["question"])
        if reason is not None or ctx.index is None:
            out.update(fallback_result({**state, **out}, reason or "no_verified_source"))
            out["trace"] = out["trace"] if isinstance(out["trace"], list) else []
            out["trace"] = [_ev(TraceStage.PLAN, plan.strategy.value, intent=plan.intent,
                                codes=codes, source_ids=plan.candidate_source_ids),
                            _ev(TraceStage.FINALIZE, "insufficient_evidence",
                                codes=[reason or "no_verified_source"])]
        return out

    def canonical_lookup(state: RagState) -> dict[str, Any]:
        plan = RetrievalPlan.model_validate(state["plan"])
        if ctx.canonical_reuse is not None:
            return _canonical_reuse(state, plan)
        key = topic_key(plan.scheme_id, plan.topic.value)
        match = ctx.canonical.find_approved(key)
        if match is None:
            return {"trace": [_ev(TraceStage.CANONICAL_LOOKUP, "no_match")]}
        return {"result": CanonicalMatchResult(
                    explainer_id=match.explainer_id, explainer_revision=match.revision,
                    topic_key=match.topic_key, routing_note="canonical_explainer_reused",
                ).model_dump(mode="json"),
                "trace": [_ev(TraceStage.CANONICAL_LOOKUP, "approved_match")]}

    def _canonical_reuse(state: RagState, plan: RetrievalPlan) -> dict[str, Any]:
        """Phase 6: reuse an approved canonical explainer *before* any fresh retrieval."""
        key = topic_key(plan.scheme_id, plan.topic.value)
        if not opts.allow_canonical:
            info = {"decision": "skipped", "reason": "regeneration_fresh_retrieval",
                    "topic_key": key}
            return {"canonical": info, "trace": [_ev(
                TraceStage.CANONICAL_LOOKUP, "not_attempted",
                codes=["regeneration_fresh_retrieval", "fresh_retrieval_required"])]}
        assert ctx.canonical_reuse is not None
        req = ReuseRequest(question=state["question"], topic=plan.topic,
                           facet=factual_facet(state["question"], plan.topic),
                           scheme_id=plan.scheme_id, plan=plan.plan)
        idx = ctx.index
        env = ReuseEnvironment(registry=reg, source_meta=ctx.source_meta,
                               chunk=(lambda cid: idx.by_id(cid)) if idx is not None
                               else (lambda cid: None),
                               now=ctx.now(), freshness_days=ctx.freshness_days)
        res = ctx.canonical_reuse.resolve(req, env)
        info = res.summary()
        codes = ["canonical_lookup_attempted"]
        if res.explainer_id is not None:
            codes.append("canonical_match_found")
        if res.accepted and res.candidate is not None:
            codes += ["canonical_reuse_accepted", "fresh_retrieval_skipped"]
            return {"canonical": info, "result": res.candidate.model_dump(mode="json"),
                    "trace": [_ev(TraceStage.CANONICAL_LOOKUP, "canonical_reuse_accepted",
                                  codes=codes, source_ids=[res.cited_source_id or ""][:1],
                                  chunk_ids=[c.chunk_id for c in res.candidate.claims])]}
        if res.explainer_id is not None:
            codes.append("canonical_reuse_rejected")
        codes += [res.reason, "fresh_retrieval_required"]
        return {"canonical": info, "trace": [_ev(
            TraceStage.CANONICAL_LOOKUP,
            "canonical_reuse_rejected" if res.explainer_id else "no_match", codes=codes)]}

    def select_sources(state: RagState) -> dict[str, Any]:
        plan = RetrievalPlan.model_validate(state["plan"])
        return {"trace": [_ev(TraceStage.SOURCE_SELECTION, "selected",
                              source_ids=plan.candidate_source_ids,
                              codes=[c.value for c in plan.required_source_categories])]}

    def retrieve(state: RagState) -> dict[str, Any]:
        plan = RetrievalPlan.model_validate(state["plan"])
        query = next((q for q in plan.search_queries if q not in state["tried_queries"]),
                     plan.search_queries[0])
        schemes: frozenset[str | None]
        if plan.scheme_id:
            schemes = frozenset({plan.scheme_id})
        elif plan.allow_scheme_definitions:
            schemes = frozenset({None, *(s.scheme_id for s in reg.schemes)})
        else:
            schemes = frozenset({None})
        flt = RetrievalFilter(
            source_ids=frozenset(plan.candidate_source_ids), scheme_ids=schemes,
            plan_types=frozenset({plan.plan.value}) if plan.plan and plan.scheme_id else None,
            topics=frozenset({plan.topic.value}) if plan.strategy is RetryStrategy.SECTION_TARGETED
            and plan.topic is not FactTopic.GENERAL else None,
        )
        assert ctx.retriever is not None
        res = ctx.retriever.retrieve(query, top_k=ctx.top_k, filters=flt)
        if opts.exclude_chunk_ids:  # chunks an independent reviewer already rejected
            res = replace(res, hits=[h for h in res.hits
                                     if h.chunk.chunk_id not in opts.exclude_chunk_ids])
        hits = [{"chunk_id": h.chunk.chunk_id, "dense": h.dense, "bm25": h.bm25,
                 "bm25_norm": h.bm25_norm, "hybrid": h.hybrid, "rank": h.rank,
                 "dense_rank": h.dense_rank, "lexical_rank": h.lexical_rank} for h in res.hits]
        searched = sorted(set(state["searched_source_ids"]) | set(plan.candidate_source_ids))
        return {
            "hits": hits, "attempt": state["attempt"] + 1,
            "tried_queries": [*state["tried_queries"], query],
            "tried_strategies": [*state["tried_strategies"], plan.strategy.value],
            "searched_source_ids": searched,
            "trace": [_ev(TraceStage.RETRIEVE, res.empty_reason or "hits",
                          retry_count=state["attempt"], codes=[plan.strategy.value],
                          source_ids=sorted({h.chunk.source_id for h in res.hits}),
                          chunk_ids=[h.chunk.chunk_id for h in res.hits],
                          scores=[round(h.hybrid, 4) for h in res.hits])],
        }

    def _hits(state: RagState):  # type: ignore[no-untyped-def]
        from groww_capstone.knowledge.retrieval import Hit

        assert ctx.index is not None
        out = []
        for h in state.get("hits", []):
            chunk = ctx.index.by_id(h["chunk_id"])
            if chunk is not None:
                out.append(Hit(chunk, h["dense"], h["bm25"], h["bm25_norm"], h["hybrid"],
                               h["rank"], h["dense_rank"], h["lexical_rank"]))
        return out

    def grade(state: RagState) -> dict[str, Any]:
        plan = RetrievalPlan.model_validate(state["plan"])
        report = grade_evidence(
            _hits(state), plan, registry=reg, source_meta=ctx.source_meta,
            min_score=ctx.min_score, freshness_days=ctx.freshness_days, now=ctx.now(),
            tried={RetryStrategy(s) for s in state["tried_strategies"]},
            question=state["question"],
        )
        g = {"sufficient": report.sufficient, "contradictory": report.contradictory,
             "selected": [x.chunk.chunk_id for x in report.selected],
             "codes": report.failure_codes(),
             "retry": report.retry.value if report.retry else None,
             "terminal": report.terminal_reason}
        decision = ("sufficient" if report.sufficient else "contradictory" if report.contradictory
                    else "insufficient")
        return {"grade": g, "trace": [_ev(
            TraceStage.GRADE, decision, retry_count=state["attempt"] - 1,
            chunk_ids=g["selected"], codes=g["codes"][:12],
            scores=[round(x.hit.dense, 4) for x in report.selected])]}

    def route_after_grade(state: RagState) -> str:
        g = state["grade"]
        if g["sufficient"]:
            return "draft"
        if g["contradictory"] or g["terminal"]:
            return "fallback"
        if g["retry"] and state["attempt"] <= ctx.max_retries:
            return "refine"
        return "fallback"

    def refine_node(state: RagState) -> dict[str, Any]:
        plan = RetrievalPlan.model_validate(state["plan"])
        strategy = RetryStrategy(state["grade"]["retry"])
        try:
            revised = refine(plan, strategy, reg, ctx.verified_ids, state["tried_queries"])
        except PlanValidationError:
            revised = None
        if revised is None:
            out = fallback_result(state, "retries_exhausted" if state["attempt"] > 1
                                  else "no_evidence")
            out["trace"] = [_ev(TraceStage.REFINE, "no_new_strategy", codes=[strategy.value],
                                retry_count=state["attempt"]), *out["trace"]]
            return out
        return {"plan": revised.model_dump(mode="json"), "trace": [_ev(
            TraceStage.REFINE, strategy.value, retry_count=state["attempt"],
            codes=[f"reason_{c}" for c in state["grade"]["codes"][:6]],
            source_ids=revised.candidate_source_ids)]}

    def fallback(state: RagState) -> dict[str, Any]:
        g = state.get("grade", {})
        reason = ("contradictory_evidence" if g.get("contradictory") else g.get("terminal")
                  or ("draft_validation_failed" if state.get("draft", {}).get("codes")
                      else "retries_exhausted" if state.get("attempt", 0) > 1 else "no_evidence"))
        return fallback_result(state, reason)

    def draft(state: RagState) -> dict[str, Any]:
        plan = RetrievalPlan.model_validate(state["plan"])
        assert ctx.index is not None
        evidence = [c for c in (ctx.index.by_id(i) for i in state["grade"]["selected"]) if c]
        scheme = reg.scheme(plan.scheme_id) if plan.scheme_id else None
        plan_kind = PlanType(evidence[0].plan_type) if evidence and evidence[0].plan_type in (
            "direct", "regular") else None
        codes = []
        parts = None
        if ctx.llm is not None:
            meta = ctx.source_meta.get(evidence[0].source_id, {}) if evidence else {}

            def check(sentences: list[str], chunks: list[Any]) -> list[str]:
                body = " ".join(sentences)
                return _validate(plan, body, chunks, evidence, meta, scheme)

            parts, code = llm_draft(ctx.llm, state["question"], evidence, check)
            codes.append(code)
        if parts is None:
            parts = extractive_draft(state["question"], plan.topic, evidence,
                                     scheme_name=scheme.display_name if scheme else None,
                                     plan=plan_kind)
            codes.append("extractive")
        if parts is None:
            return {"draft": {"codes": ["no_supporting_sentence"]},
                    "trace": [_ev(TraceStage.DRAFT, "no_draft", codes=codes)]}
        return {"draft": {"sentences": parts.sentences,
                          "claim_chunk_ids": [c.chunk_id for c in parts.claim_chunks],
                          "codes": []},
                "trace": [_ev(TraceStage.DRAFT, "drafted", codes=codes,
                              chunk_ids=[c.chunk_id for c in parts.claim_chunks])]}

    def _validate(plan: RetrievalPlan, body: str, claim_chunks: list[Any], evidence: list[Any],
                  meta: dict[str, Any], scheme: Any) -> list[str]:
        if not claim_chunks:
            return ["no_claims"]
        src = reg.get(claim_chunks[0].source_id)
        checked = _last_checked(meta)
        footer = f"Last updated from sources: {checked.isoformat()}" if checked else ""
        url = src.official_url if src else ""
        return validate_factual_draft(
            body=body, customer_text=f"{body}\n\nSource: {url}\n{footer}", footer=footer,
            cited_source_id=claim_chunks[0].source_id,
            cited_revision=claim_chunks[0].source_revision, claim_chunks=claim_chunks,
            evidence_chunks=evidence, registry=reg, scheme_id=plan.scheme_id, plan=plan.plan,
            topic=plan.topic, index_revision=meta.get("revision"), last_checked=checked,
            scheme_display_name=scheme.display_name if scheme else None,
        )

    def validate(state: RagState) -> dict[str, Any]:
        d = state["draft"]
        if d.get("codes"):
            return {"trace": [_ev(TraceStage.VALIDATE, "failed", codes=d["codes"])]}
        plan = RetrievalPlan.model_validate(state["plan"])
        assert ctx.index is not None
        chunks = [ctx.index.by_id(i) for i in d["claim_chunk_ids"]]
        evidence = [c for c in (ctx.index.by_id(i) for i in state["grade"]["selected"]) if c]
        meta = ctx.source_meta.get(chunks[0].source_id, {}) if chunks and chunks[0] else {}
        scheme = reg.scheme(plan.scheme_id) if plan.scheme_id else None
        codes = _validate(plan, " ".join(d["sentences"]), chunks, evidence, meta, scheme)
        return {"draft": {**d, "codes": codes},
                "trace": [_ev(TraceStage.VALIDATE, "passed" if not codes else "failed",
                              codes=codes or ["grounded"], chunk_ids=d["claim_chunk_ids"])]}

    def finalize(state: RagState) -> dict[str, Any]:
        plan = RetrievalPlan.model_validate(state["plan"])
        d = state["draft"]
        assert ctx.index is not None
        chunks = [ctx.index.by_id(i) for i in d["claim_chunk_ids"]]
        first = chunks[0]
        assert first is not None
        src = reg.require(first.source_id)
        meta = ctx.source_meta[first.source_id]
        checked = _last_checked(meta)
        assert checked is not None
        effective = sorted({e for c in chunks if c for e in c.effective_dates})
        body = " ".join(d["sentences"])
        claims = []
        for i, (sentence, c) in enumerate(zip(d["sentences"], chunks, strict=True)):
            assert c is not None
            core = sentence.split(": ", 1)[-1].rstrip(".")
            pos = c.text.find(core[:40]) if core else -1
            start = c.start + max(pos, 0)
            claims.append(ClaimEvidence(sentence_index=i, chunk_id=c.chunk_id,
                                        source_id=c.source_id, start=start,
                                        end=min(c.end, start + len(core)) if pos >= 0 else c.end))
        result = FactualDraftCandidate(
            body=body,
            citation=EvidenceRef(source_id=src.source_id, source_revision=meta["revision"],
                                 official_url=src.official_url, title=src.title,
                                 chunk_id=first.chunk_id),
            sources_last_checked=checked,
            effective_date=date.fromisoformat(effective[0]) if len(effective) == 1 else None,
            footer=f"Last updated from sources: {checked.isoformat()}",
            claims=claims, topic=plan.topic, scheme_id=plan.scheme_id,
            plan=PlanType(first.plan_type) if first.plan_type in ("direct", "regular") else None,
            routing_note=f"factual_draft:{plan.topic.value}:attempts_{state['attempt']}",
        )
        return {"result": result.model_dump(mode="json"),
                "trace": [_ev(TraceStage.FINALIZE, "factual_draft", source_ids=[src.source_id],
                              chunk_ids=d["claim_chunk_ids"],
                              retry_count=state["attempt"] - 1)]}

    # ------------------------------------------------------------------ wiring
    g = StateGraph(RagState)
    for name, fn in [("intake", intake), ("scope_check", scope_check),
                     ("plan_retrieval", plan_retrieval), ("canonical_lookup", canonical_lookup),
                     ("select_sources", select_sources), ("retrieve", retrieve), ("grade", grade),
                     ("refine", refine_node), ("draft", draft), ("validate", validate),
                     ("finalize", finalize), ("fallback", fallback)]:
        g.add_node(name, _guarded(fn))

    def done_or(next_node: str) -> Callable[[RagState], str]:
        return lambda s: END if s.get("result") else next_node

    g.add_edge(START, "intake")
    g.add_edge("intake", "scope_check")
    g.add_conditional_edges("scope_check", done_or("plan_retrieval"))
    g.add_conditional_edges("plan_retrieval", done_or("canonical_lookup"))
    g.add_conditional_edges("canonical_lookup", done_or("select_sources"))
    g.add_edge("select_sources", "retrieve")
    g.add_edge("retrieve", "grade")
    g.add_conditional_edges("grade", route_after_grade,
                            {"draft": "draft", "refine": "refine", "fallback": "fallback"})
    g.add_conditional_edges("refine", done_or("retrieve"))
    g.add_edge("draft", "validate")
    g.add_conditional_edges("validate", lambda s: "fallback" if s["draft"].get("codes")
                            else "finalize", {"fallback": "fallback", "finalize": "finalize"})
    g.add_edge("finalize", END)
    g.add_edge("fallback", END)
    return g.compile()


def _last_checked(meta: dict[str, Any]) -> date | None:
    if not meta.get("last_checked_at"):
        return None
    return to_ist(parse_utc(meta["last_checked_at"])).date()


def recursion_limit(max_retries: int) -> int:
    """Nodes on the longest path: 5 fixed + 3 per retrieval round + 3 to finish, plus margin."""
    return 5 + 3 * (max_retries + 1) + 3 + 4


def run_agentic_rag(question: SanitizedText, ctx: RagContext,
                    options: RagRunOptions | None = None) -> RagRun:
    """Run the subgraph on a privacy-sanitized question and return a validated result."""
    if not isinstance(question, SanitizedText):
        raise TypeError("run_agentic_rag accepts only SanitizedText from a privacy guard")
    if options is not None:
        retries = ctx.max_retries if options.max_retries is None else max(
            0, min(options.max_retries, ctx.max_retries))
        ctx = replace(ctx, max_retries=retries,
                      llm=None if options.deterministic_only else ctx.llm)
    graph = build_graph(ctx, options)
    initial = guard_agent_state({"question": question.value, "trace": []})
    final = graph.invoke(initial, config={"recursion_limit": recursion_limit(ctx.max_retries)})
    result = RAG_RESULT_ADAPTER.validate_python(final["result"])
    plan = RetrievalPlan.model_validate(final["plan"]) if final.get("plan") else None
    trace = [TraceEvent.model_validate(t) for t in final.get("trace", [])]
    return RagRun(result=result, trace=trace, retrieval_attempts=min(final.get("attempt", 0), 4),
                  final_plan=plan,
                  evidence_chunk_ids=list(final.get("grade", {}).get("selected", [])),
                  searched_source_ids=list(final.get("searched_source_ids", [])),
                  canonical=final.get("canonical"))


__all__ = ["RagContext", "RagRunOptions", "ScopeCategory", "build_graph", "recursion_limit",
           "run_agentic_rag"]
