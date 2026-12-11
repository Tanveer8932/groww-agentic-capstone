"""Weekly feedback LangGraph workflow (Phase 5).

    initialize → select_period → load_reviews → validate_sufficiency ─(insufficient)─┐
                                                      │ sufficient                     │
                                                      ▼                                │
      discover_themes → assign_reviews → rank_themes → detect_confusion →              │
      select_quotes → propose_actions → compose_pulse → retrieve_evidence →            │
      generate_explainer → validate ─(pulse invalid, repair budget left)→ repair_pulse │
                              │                         └──────────▶ compose_pulse     │
                              ▼                                                        │
                           persist ◀───────────────────────────────────────────────────┘
                              ▼
                        approval_gate → END   (stops: no external action, no approval)

Three agents, clearly separated:

* **Theme Clustering Agent** — ``discover_themes`` / ``assign_reviews`` / ``rank_themes``
  (:mod:`.themes`; LLM proposals are validated, counts are computed by code);
* **Weekly Pulse Agent** — ``detect_confusion`` / ``select_quotes`` / ``propose_actions`` /
  ``compose_pulse`` (:mod:`.confusion`, :mod:`.quotes`, :mod:`.actions`, :mod:`.pulse`);
* **Canonical Explainer Agent** — ``retrieve_evidence`` / ``generate_explainer``
  (:mod:`.explainer`).

The independent reviewer (:mod:`.reviewer`) runs in ``validate`` as a mandatory gate.

* **Bounded**: one optional repair of the pulse (``MAX_PULSE_REPAIRS``); LLM calls share one
  budgeted client per run (no nested retry loops: the client's single repair attempt is the only
  LLM retry); LangGraph's recursion limit is a hard backstop.
* **Privacy**: graph state holds IDs, codes, counts and already-sanitized artefact text; every node
  update passes :func:`guard_agent_state`. Review texts stay in the run workspace (loaded from the
  sanitized store), never in logs or traces.
* **No external writes**: the graph ends at ``approval_gate``; it never calls Google Docs, Gmail,
  or MCP, and never creates an approval.
"""

from __future__ import annotations

import operator
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from groww_capstone.approvals.binding import content_sha256
from groww_capstone.errors import AppError
from groww_capstone.feedback import actions as actions_mod
from groww_capstone.feedback import confusion as confusion_mod
from groww_capstone.feedback import explainer as explainer_mod
from groww_capstone.feedback import pulse as pulse_mod
from groww_capstone.feedback import question_frequency as qf_mod
from groww_capstone.feedback import quotes as quotes_mod
from groww_capstone.feedback import reviewer as reviewer_mod
from groww_capstone.feedback import themes as themes_mod
from groww_capstone.feedback.selection import (
    ReviewSelection,
    assess,
    load_reviews,
    select_period,
)
from groww_capstone.llm.base import LlmBudgetError, LlmOutputError, LlmProviderError
from groww_capstone.llm.client import StructuredLlmClient
from groww_capstone.models.common import new_id, stable_id
from groww_capstone.models.domain import (
    TOP_THEMES,
    CanonicalExplainer,
    EvidenceReference,
    ProductActionIdea,
    ReviewQuote,
    Theme,
    WeeklyPulse,
)
from groww_capstone.models.enums import DatasetKind, IncompleteReason, RunStatus
from groww_capstone.privacy.guards import guard_agent_state
from groww_capstone.rag.scope import INJECTION
from groww_capstone.storage.repositories import Storage
from groww_capstone.storage.weekly import ExplainerRow, PulseRow, ThemeRow, WeeklyResult
from groww_capstone.timeutils import utc_now

MAX_PULSE_REPAIRS = 1


class WeeklyWorkflowError(AppError):
    """A gate stopped the run. ``reason_code`` is a fixed safe code (never content)."""

    public_message = "The weekly workflow stopped safely."

    def __init__(self, reason_code: str) -> None:
        super().__init__()
        self.reason_code = reason_code


class WeeklyStage:
    INITIALIZE = "initialize"
    SELECT_PERIOD = "select_period"
    LOAD_REVIEWS = "load_reviews"
    VALIDATE_SUFFICIENCY = "validate_sufficiency"
    DISCOVER_THEMES = "discover_themes"
    ASSIGN_REVIEWS = "assign_reviews"
    RANK_THEMES = "rank_themes"
    DETECT_CONFUSION = "detect_confusion"
    SELECT_QUOTES = "select_quotes"
    PROPOSE_ACTIONS = "propose_actions"
    COMPOSE_PULSE = "compose_pulse"
    RETRIEVE_EVIDENCE = "retrieve_evidence"
    GENERATE_EXPLAINER = "generate_explainer"
    VALIDATE = "validate"
    REPAIR_PULSE = "repair_pulse"
    PERSIST = "persist"
    APPROVAL_GATE = "approval_gate"
    ANALYSE_QUESTIONS = "analyse_questions"  # Phase 6: recurring investor questions


@dataclass
class WeeklyContext:
    """Per-run dependencies and the in-memory workspace (not persisted, not logged)."""

    storage: Storage
    knowledge: explainer_mod.ExplainerKnowledge
    run_id: str
    mode: DatasetKind
    iso_week: str | None
    expected_dataset_revision: str
    min_reviews: int
    live_max_age_days: int
    llm: StructuredLlmClient | None = None
    now: Callable[[], datetime] = utc_now
    # ---- workspace (filled by nodes)
    selection: ReviewSelection | None = None
    proposal: dict[str, themes_mod.Assignment] = field(default_factory=dict)
    proposal_defs: dict[str, tuple[str, str]] = field(default_factory=dict)
    clustering: themes_mod.ClusteringResult | None = None
    confusion: confusion_mod.ConfusionAnalysis | None = None
    quotes: list[quotes_mod.VerifiedQuote] = field(default_factory=list)
    actions: list[actions_mod.ProposedAction] = field(default_factory=list)
    content: pulse_mod.PulseContent | None = None
    rendered: pulse_mod.RenderedPulse | None = None
    explainer: explainer_mod.ExplainerDraft | explainer_mod.ExplainerBlocked | None = None
    pulse_review: reviewer_mod.WeeklyReview | None = None
    explainer_review: reviewer_mod.WeeklyReview | None = None
    # ---- Phase 6 (direction A): recurring investor questions
    questions: qf_mod.QuestionFrequencyService | None = None
    include_synthetic_questions: bool = False
    expected_question_revision: str | None = None
    question_analysis: qf_mod.FrequencyAnalysis | None = None
    question_review: reviewer_mod.WeeklyReview | None = None
    #: every explainer topic attempted, in priority order: (candidate, draft | blocked)
    explainer_attempts: list[tuple[explainer_mod.ExplainerCandidate,
                                   explainer_mod.ExplainerDraft | explainer_mod.ExplainerBlocked]
                             ] = field(default_factory=list)


class WeeklyState(TypedDict, total=False):
    run_id: str
    status: str
    sufficient: bool
    insufficient_reason: str
    input_count: int
    eligible_count: int
    clustering_method: str
    clustering_fallback: str
    theme_ids: list[str]
    top_theme_counts: list[int]
    unclassified_count: int
    confusion_category: str
    quote_review_ids: list[str]
    action_generation: str
    action_fallback: str
    pulse_word_count: int
    pulse_body: str
    pulse_outcome: str
    pulse_incomplete_reason: str
    explainer_outcome: str
    explainer_topic: str
    pulse_repairs: int
    question_groups: int
    question_triggered_counts: list[int]
    review_codes: list[str]
    persisted: bool
    trace: Annotated[list[dict[str, Any]], operator.add]


def _ev(stage: str, decision: str, **kw: Any) -> dict[str, Any]:
    event: dict[str, Any] = {"stage": stage, "decision": decision}
    event.update({k: v for k, v in kw.items() if v not in (None, [], {})})
    return event


def recursion_limit() -> int:
    """18 nodes on the longest path plus one repair loop (repair, compose, retrieve, generate,
    validate = 5); doubled as a hard backstop."""
    return 48


def build_weekly_graph(ctx: WeeklyContext):  # type: ignore[no-untyped-def]
    # ---------------------------------------------------------------- stages 1-4
    def initialize(state: WeeklyState) -> dict[str, Any]:
        return {"run_id": ctx.run_id, "pulse_repairs": 0,
                "trace": [_ev(WeeklyStage.INITIALIZE, "started", mode=ctx.mode.value,
                              llm="configured" if ctx.llm is not None else "not_configured")]}

    def select_period_node(state: WeeklyState) -> dict[str, Any]:
        period = select_period(ctx.mode, iso_week=ctx.iso_week, storage=ctx.storage,
                               live_max_age_days=ctx.live_max_age_days, now=ctx.now())
        ctx.selection = ReviewSelection(period, [], [])
        return {"trace": [_ev(WeeklyStage.SELECT_PERIOD, "selected",
                              iso_week=period.window.iso_week,
                              codes=["stale_live_data"] if period.stale else [])]}

    def load_reviews_node(state: WeeklyState) -> dict[str, Any]:
        assert ctx.selection is not None
        sel = load_reviews(ctx.selection.period, ctx.storage)
        if sel.dataset_revision != ctx.expected_dataset_revision:
            raise WeeklyWorkflowError("dataset_changed")
        ctx.selection = sel
        injected = sum(1 for r in sel.eligible if INJECTION.search(r.text))
        codes = sorted(set(sel.exclusions.values()))
        if injected:
            codes.append("instruction_like_review_text_treated_as_data")
        return {"input_count": sel.input_count, "eligible_count": sel.eligible_count,
                "trace": [_ev(WeeklyStage.LOAD_REVIEWS, "loaded", input=sel.input_count,
                              eligible=sel.eligible_count, codes=codes)]}

    def analyse_questions(state: WeeklyState) -> dict[str, Any]:
        """Direction A: group the week's eligible investor-question occurrences and apply the
        five-occurrence trigger. Opaque IDs, codes and counts only enter state and trace."""
        assert ctx.selection is not None
        if ctx.questions is None:
            return {"question_groups": 0, "question_triggered_counts": [],
                    "trace": [_ev(WeeklyStage.ANALYSE_QUESTIONS, "not_configured")]}
        week = ctx.selection.period.window.iso_week
        a = ctx.questions.analyse(week, ctx.include_synthetic_questions)
        if ctx.expected_question_revision is not None and (
                a.fingerprint != ctx.expected_question_revision):
            raise WeeklyWorkflowError("question_dataset_changed")
        ctx.question_analysis = a
        codes = ["synthetic_demonstration"] if ctx.include_synthetic_questions else []
        return {"question_groups": len(a.groups),
                "question_triggered_counts": [g.count for g in a.triggered],
                "trace": [_ev(WeeklyStage.ANALYSE_QUESTIONS,
                              "triggered" if a.triggered else "none_triggered",
                              eligible=a.eligible_count, groups=len(a.groups),
                              triggered=[g.group_id for g in a.triggered],
                              counts=[g.count for g in a.triggered],
                              threshold=qf_mod.FREQUENCY_THRESHOLD, codes=codes)]}

    def validate_sufficiency(state: WeeklyState) -> dict[str, Any]:
        assert ctx.selection is not None
        res = assess(ctx.selection, ctx.min_reviews)
        out: dict[str, Any] = {"sufficient": res.sufficient}
        if not res.sufficient:
            out["insufficient_reason"] = res.reason.value  # type: ignore[union-attr]
        out["trace"] = [_ev(WeeklyStage.VALIDATE_SUFFICIENCY,
                            "sufficient" if res.sufficient else "insufficient",
                            minimum=ctx.min_reviews,
                            codes=[res.reason.value] if res.reason else [])]
        return out

    # ---------------------------------------------------------------- Theme Clustering Agent
    def discover_themes(state: WeeklyState) -> dict[str, Any]:
        assert ctx.selection is not None
        eligible = ctx.selection.eligible
        fallback = None
        method = themes_mod.METHOD_DETERMINISTIC
        ctx.proposal_defs = {a.key: (a.label, a.description) for a in themes_mod.AREAS}
        if ctx.llm is not None:
            try:
                ctx.proposal, llm_defs = themes_mod.llm_assign(ctx.llm, eligible)
                ctx.proposal_defs = {k: (t.label, t.description) for k, t in llm_defs.items()}
                method = themes_mod.METHOD_LLM
            except (LlmProviderError, LlmOutputError, LlmBudgetError) as exc:
                fallback = ("llm_budget_exhausted" if isinstance(exc, LlmBudgetError) else
                            "llm_output_invalid" if isinstance(exc, LlmOutputError) else
                            "llm_provider_unavailable")
        if method == themes_mod.METHOD_DETERMINISTIC:
            ctx.proposal = themes_mod.deterministic_assign(eligible)
        candidates = sorted({a.theme_key for a in ctx.proposal.values()} - {themes_mod.UNCLASSIFIED})
        return {"clustering_method": method, "clustering_fallback": fallback or "",
                "trace": [_ev(WeeklyStage.DISCOVER_THEMES, method, candidates=len(candidates),
                              codes=[fallback] if fallback else [])]}

    def assign_reviews(state: WeeklyState) -> dict[str, Any]:
        """Gate: every proposed assignment refers to an eligible review, exactly once."""
        assert ctx.selection is not None
        eligible_ids = {r.review_id for r in ctx.selection.eligible}
        if set(ctx.proposal) - eligible_ids:
            raise WeeklyWorkflowError("unknown_review_id")
        missing = eligible_ids - set(ctx.proposal)
        for rid in missing:  # not assigned by the proposer: explicitly unclassified
            ctx.proposal[rid] = themes_mod.Assignment(rid, themes_mod.UNCLASSIFIED)
        if any(a.theme_key != themes_mod.UNCLASSIFIED and a.theme_key not in ctx.proposal_defs
               for a in ctx.proposal.values()):
            raise WeeklyWorkflowError("unknown_theme_key")
        return {"trace": [_ev(WeeklyStage.ASSIGN_REVIEWS, "assigned",
                              assigned=sum(a.theme_key != themes_mod.UNCLASSIFIED
                                           for a in ctx.proposal.values()))]}

    def rank_themes(state: WeeklyState) -> dict[str, Any]:
        assert ctx.selection is not None
        result = themes_mod.rank_clusters(ctx.run_id, ctx.proposal, ctx.selection.eligible,
                                          ctx.proposal_defs, state["clustering_method"])
        result.fallback_reason = state.get("clustering_fallback") or None
        ctx.clustering = result
        return {"theme_ids": [t.theme_id for t in result.themes],
                "top_theme_counts": [t.review_count for t in result.top],
                "unclassified_count": len(result.unclassified),
                "trace": [_ev(WeeklyStage.RANK_THEMES, "ranked", themes=len(result.themes),
                              top_counts=[t.review_count for t in result.top],
                              unclassified=len(result.unclassified), codes=result.codes)]}

    # ---------------------------------------------------------------- Weekly Pulse Agent
    def detect_confusion(state: WeeklyState) -> dict[str, Any]:
        assert ctx.selection is not None and ctx.clustering is not None
        analysis = confusion_mod.analyse(ctx.run_id, ctx.selection.eligible, ctx.clustering,
                                         explainer_mod.topic_sources(ctx.knowledge))
        ctx.confusion = analysis
        sel = analysis.selected
        return {"confusion_category": sel.category if sel else "",
                "trace": [_ev(WeeklyStage.DETECT_CONFUSION,
                              "recurring" if sel else "none_recurring",
                              categories=[c.category for c in analysis.recurring],
                              counts=[c.review_count for c in analysis.recurring])]}

    def select_quotes_node(state: WeeklyState) -> dict[str, Any]:
        assert ctx.selection is not None and ctx.clustering is not None
        ctx.quotes = quotes_mod.select_quotes(ctx.clustering, ctx.selection.eligible)
        return {"quote_review_ids": [q.review_id for q in ctx.quotes],
                "trace": [_ev(WeeklyStage.SELECT_QUOTES, "selected", count=len(ctx.quotes))]}

    def propose_actions_node(state: WeeklyState) -> dict[str, Any]:
        assert ctx.selection is not None and ctx.clustering is not None
        llm = ctx.llm if state.get("pulse_repairs", 0) == 0 else None
        acts, generation, fallback = actions_mod.propose_actions(
            ctx.clustering, ctx.selection.eligible, llm)
        ctx.actions = acts
        return {"action_generation": generation, "action_fallback": fallback or "",
                "trace": [_ev(WeeklyStage.PROPOSE_ACTIONS, generation, count=len(acts),
                              codes=[fallback] if fallback else [])]}

    def compose_pulse(state: WeeklyState) -> dict[str, Any]:
        assert ctx.selection is not None and ctx.clustering is not None
        sel, cl = ctx.selection, ctx.clustering
        method = cl.method
        notes = pulse_mod.data_notes(ctx.mode, method, cl.fallback_reason or
                                     state.get("action_fallback") or None)
        ctx.content = pulse_mod.PulseContent(
            iso_week=sel.period.window.iso_week, mode=ctx.mode, period_label=sel.period.label,
            input_count=sel.input_count, eligible_count=sel.eligible_count,
            theme_count=len(cl.themes), unclassified_count=len(cl.unclassified),
            top_themes=tuple(cl.top), confusion=ctx.confusion.selected if ctx.confusion else None,
            quotes=tuple(ctx.quotes), actions=tuple(ctx.actions), clustering_method=method,
            notes=notes, questions=_question_section(ctx))
        lengths = {r.review_id: len(r.text) for r in sel.eligible}
        incomplete = None
        if len(cl.themes) < TOP_THEMES:
            incomplete = IncompleteReason.INSUFFICIENT_THEMES
        elif len(ctx.quotes) < 3:
            incomplete = IncompleteReason.INSUFFICIENT_QUOTES
        elif len(ctx.actions) < 3:
            incomplete = IncompleteReason.INSUFFICIENT_ACTIONS
        ctx.rendered = None if incomplete else pulse_mod.render_within_limit(ctx.content, lengths)
        if incomplete is None and ctx.rendered is None:
            incomplete = IncompleteReason.VALIDATION_FAILED
        out: dict[str, Any] = {
            "pulse_outcome": "incomplete" if incomplete else "completed",
            "pulse_incomplete_reason": incomplete.value if incomplete else "",
            "pulse_word_count": ctx.rendered.word_count if ctx.rendered else 0,
            "pulse_body": ctx.rendered.body_markdown if ctx.rendered else "",
            "trace": [_ev(WeeklyStage.COMPOSE_PULSE, "incomplete" if incomplete else "rendered",
                          words=ctx.rendered.word_count if ctx.rendered else None,
                          detail_level=ctx.rendered.detail_level if ctx.rendered else None,
                          codes=[incomplete.value] if incomplete else [])],
        }
        return out

    # ---------------------------------------------------------------- Canonical Explainer Agent
    def _candidates() -> list[explainer_mod.ExplainerCandidate]:
        sel = ctx.confusion.selected if ctx.confusion else None
        groups = ctx.question_analysis.triggered if ctx.question_analysis else []
        return explainer_mod.explainer_candidates(sel, groups,
                                                  explainer_mod.topic_sources(ctx.knowledge))

    def retrieve_evidence(state: WeeklyState) -> dict[str, Any]:
        cands = _candidates()
        if not cands:
            return {"trace": [_ev(WeeklyStage.RETRIEVE_EVIDENCE, "not_applicable")]}
        first = cands[0].confusion
        return {"trace": [_ev(WeeklyStage.RETRIEVE_EVIDENCE,
                              "candidates" if first.candidate_source_ids else "no_official_coverage",
                              topic=first.factual_topic.value if first.factual_topic else None,
                              source_ids=list(first.candidate_source_ids),
                              topics=[c.topic_key for c in cands],
                              origins=[c.origin for c in cands],
                              codes=[first.reason_code] if first.reason_code else [])]}

    def generate_explainer(state: WeeklyState) -> dict[str, Any]:
        """Explain candidates in priority order until one yields a draft. A blocked higher-priority
        topic stays recorded (never silently replaced) next to any later, separately identified
        explainer."""
        ctx.explainer_attempts = []
        events = []
        for cand in _candidates():
            result = cand.pre_blocked or explainer_mod.generate(cand.confusion, ctx.knowledge)
            assert result is not None
            ctx.explainer_attempts.append((cand, result))
            if isinstance(result, explainer_mod.ExplainerBlocked):
                events.append(_ev(WeeklyStage.GENERATE_EXPLAINER, "blocked", origin=cand.origin,
                                  topic=result.topic_key, codes=[result.reason, *result.codes],
                                  source_ids=list(result.available_source_ids)))
                continue
            events.append(_ev(WeeklyStage.GENERATE_EXPLAINER, "candidate", origin=cand.origin,
                              topic=result.topic_key, bullets=len(result.bullets),
                              source_ids=[x.source_id for x in result.sources],
                              chunk_ids=[c.chunk_id for c in result.claims],
                              question_group_ids=list(cand.question_group_ids)))
            break
        if not ctx.explainer_attempts:
            ctx.explainer = None
            return {"explainer_outcome": "not_applicable",
                    "trace": [_ev(WeeklyStage.GENERATE_EXPLAINER, "not_applicable",
                                  codes=["no_recurring_confusion_or_question"])]}
        last = ctx.explainer_attempts[-1][1]
        ctx.explainer = last if isinstance(last, explainer_mod.ExplainerDraft) else (
            ctx.explainer_attempts[0][1])
        outcome = "candidate" if isinstance(last, explainer_mod.ExplainerDraft) else "blocked"
        return {"explainer_outcome": outcome, "explainer_topic": ctx.explainer.topic_key,
                "trace": events}

    # ---------------------------------------------------------------- independent reviewer
    def validate(state: WeeklyState) -> dict[str, Any]:
        assert ctx.selection is not None and ctx.clustering is not None
        codes: list[str] = []
        out: dict[str, Any] = {}
        ctx.pulse_review = None
        if state.get("pulse_outcome") == "completed" and ctx.content is not None:
            ctx.pulse_review = reviewer_mod.review_pulse(ctx.content, ctx.rendered,
                                                         ctx.clustering, ctx.selection.eligible)
            codes += [f"pulse.{c}" for c in ctx.pulse_review.codes]
            if ctx.pulse_review.passed:
                try:  # structural model gate (exactly 3 quotes/actions, ≤ 250 words, labels)
                    _pulse_model(ctx)
                except ValueError:
                    ctx.pulse_review.findings.append(("grounding", "pulse_model_invalid",
                                                      "blocking"))
                    codes.append("pulse.pulse_model_invalid")
        if ctx.question_analysis is not None:
            # independent re-validation of the recurring-question counts against the stored
            # occurrence records; a failure makes the pulse non-approvable
            ctx.question_review = reviewer_mod.review_question_analysis(
                ctx.question_analysis, ctx.storage,
                iso_week=ctx.question_analysis.iso_week,
                include_synthetic=ctx.include_synthetic_questions)
            codes += [f"questions.{c}" for c in ctx.question_review.codes]
            if ctx.pulse_review is not None:
                ctx.pulse_review.findings.extend(ctx.question_review.findings)
        e = ctx.explainer
        if isinstance(e, explainer_mod.ExplainerDraft):
            cand = ctx.explainer_attempts[-1][0]
            ctx.explainer_review = reviewer_mod.review_explainer(
                e, cand.confusion, ctx.knowledge, ctx.now())
            codes += [f"explainer.{c}" for c in ctx.explainer_review.codes]
            out["explainer_outcome"] = "completed" if ctx.explainer_review.passed else "blocked"
        out["review_codes"] = codes
        out["trace"] = [_ev(WeeklyStage.VALIDATE, "reviewed", codes=codes,
                            pulse=("pass" if ctx.pulse_review and ctx.pulse_review.passed else
                                   "fail" if ctx.pulse_review else None))]
        return out

    def repair_pulse(state: WeeklyState) -> dict[str, Any]:
        """One bounded repair: discard model-proposed actions and use the deterministic,
        evidence-triggered ones. Quotes and counts are never altered."""
        return {"pulse_repairs": state.get("pulse_repairs", 0) + 1,
                "trace": [_ev(WeeklyStage.REPAIR_PULSE, "deterministic_actions")]}

    def repair_actions(state: WeeklyState) -> dict[str, Any]:
        assert ctx.selection is not None and ctx.clustering is not None
        ctx.actions = actions_mod.deterministic_actions(ctx.clustering, ctx.selection.eligible)
        return {"action_generation": "deterministic_template",
                "action_fallback": "llm_actions_rejected_by_reviewer",
                "trace": [_ev(WeeklyStage.PROPOSE_ACTIONS, "deterministic_template",
                              count=len(ctx.actions), codes=["repair"])]}

    # ---------------------------------------------------------------- persistence and gate
    def persist(state: WeeklyState) -> dict[str, Any]:
        result = _build_result(ctx, state)
        events = [_ev(WeeklyStage.PERSIST, result.status), _gate_event(result.status)]
        result.trace = [*result.trace, *events]  # the stored trace ends at the approval gate
        ctx.storage.weekly.finish(result)
        return {"status": result.status, "persisted": True,
                "pulse_outcome": result.pulse_outcome or "",
                "explainer_outcome": result.explainer_outcome or "",
                "trace": [events[0]]}

    def approval_gate(state: WeeklyState) -> dict[str, Any]:
        """Stops here. No approval is created and no external action is executed."""
        return {"trace": [_gate_event(state.get("status", ""))]}

    # ---------------------------------------------------------------- routing
    def after_sufficiency(state: WeeklyState) -> str:
        return WeeklyStage.DISCOVER_THEMES if state.get("sufficient") else WeeklyStage.PERSIST

    def after_validate(state: WeeklyState) -> str:
        failed = ctx.pulse_review is not None and not ctx.pulse_review.passed
        if (failed and state.get("action_generation") == "llm_structured"
                and state.get("pulse_repairs", 0) < MAX_PULSE_REPAIRS):
            return WeeklyStage.REPAIR_PULSE
        return WeeklyStage.PERSIST

    g = StateGraph(WeeklyState)
    nodes: list[tuple[str, Callable[[WeeklyState], dict[str, Any]]]] = [
        (WeeklyStage.INITIALIZE, initialize), (WeeklyStage.SELECT_PERIOD, select_period_node),
        (WeeklyStage.LOAD_REVIEWS, load_reviews_node),
        (WeeklyStage.ANALYSE_QUESTIONS, analyse_questions),
        (WeeklyStage.VALIDATE_SUFFICIENCY, validate_sufficiency),
        (WeeklyStage.DISCOVER_THEMES, discover_themes),
        (WeeklyStage.ASSIGN_REVIEWS, assign_reviews), (WeeklyStage.RANK_THEMES, rank_themes),
        (WeeklyStage.DETECT_CONFUSION, detect_confusion),
        (WeeklyStage.SELECT_QUOTES, select_quotes_node),
        (WeeklyStage.PROPOSE_ACTIONS, propose_actions_node),
        (WeeklyStage.COMPOSE_PULSE, compose_pulse),
        (WeeklyStage.RETRIEVE_EVIDENCE, retrieve_evidence),
        (WeeklyStage.GENERATE_EXPLAINER, generate_explainer), (WeeklyStage.VALIDATE, validate),
        (WeeklyStage.REPAIR_PULSE, repair_pulse), ("repair_actions", repair_actions),
        (WeeklyStage.PERSIST, persist), (WeeklyStage.APPROVAL_GATE, approval_gate),
    ]
    for name, fn in nodes:
        g.add_node(name, _guarded(fn))
    chain = [WeeklyStage.INITIALIZE, WeeklyStage.SELECT_PERIOD, WeeklyStage.LOAD_REVIEWS,
             WeeklyStage.ANALYSE_QUESTIONS, WeeklyStage.VALIDATE_SUFFICIENCY]
    g.add_edge(START, chain[0])
    for a, b in zip(chain, chain[1:], strict=False):
        g.add_edge(a, b)
    g.add_conditional_edges(WeeklyStage.VALIDATE_SUFFICIENCY, after_sufficiency,
                            {WeeklyStage.DISCOVER_THEMES: WeeklyStage.DISCOVER_THEMES,
                             WeeklyStage.PERSIST: WeeklyStage.PERSIST})
    chain = [WeeklyStage.DISCOVER_THEMES, WeeklyStage.ASSIGN_REVIEWS, WeeklyStage.RANK_THEMES,
             WeeklyStage.DETECT_CONFUSION, WeeklyStage.SELECT_QUOTES, WeeklyStage.PROPOSE_ACTIONS,
             WeeklyStage.COMPOSE_PULSE]
    for a, b in zip(chain, chain[1:], strict=False):
        g.add_edge(a, b)
    # After a pulse repair the explainer is already generated: go straight back to validation.
    g.add_conditional_edges(
        WeeklyStage.COMPOSE_PULSE,
        lambda s: WeeklyStage.VALIDATE if s.get("pulse_repairs", 0) else WeeklyStage.RETRIEVE_EVIDENCE,
        {WeeklyStage.VALIDATE: WeeklyStage.VALIDATE,
         WeeklyStage.RETRIEVE_EVIDENCE: WeeklyStage.RETRIEVE_EVIDENCE})
    g.add_edge(WeeklyStage.RETRIEVE_EVIDENCE, WeeklyStage.GENERATE_EXPLAINER)
    g.add_edge(WeeklyStage.GENERATE_EXPLAINER, WeeklyStage.VALIDATE)
    g.add_conditional_edges(WeeklyStage.VALIDATE, after_validate,
                            {WeeklyStage.REPAIR_PULSE: WeeklyStage.REPAIR_PULSE,
                             WeeklyStage.PERSIST: WeeklyStage.PERSIST})
    g.add_edge(WeeklyStage.REPAIR_PULSE, "repair_actions")
    g.add_edge("repair_actions", WeeklyStage.COMPOSE_PULSE)
    g.add_edge(WeeklyStage.PERSIST, WeeklyStage.APPROVAL_GATE)
    g.add_edge(WeeklyStage.APPROVAL_GATE, END)
    return g.compile()


def _question_section(ctx: WeeklyContext) -> pulse_mod.QuestionSection | None:
    a = ctx.question_analysis
    if a is None:
        return None
    return pulse_mod.QuestionSection(
        triggered=tuple(pulse_mod.RecurringQuestionLine(g.group_id, g.display_label, g.count)
                        for g in a.triggered),
        demonstration=ctx.include_synthetic_questions)


def question_structured(ctx: WeeklyContext) -> dict[str, Any]:
    a = ctx.question_analysis
    if a is None:
        return {"status": "not_configured", "items": []}
    return {"status": "connected", "analysis_id": a.analysis_id, "iso_week": a.iso_week,
            "threshold": a.threshold, "grouping_version": a.grouping_version,
            # the hex fingerprint stays in its own hash column (question_frequency_analyses);
            # free-text JSON is privacy-scanned and long hex digit runs read as identifiers
            "eligible_occurrences": a.eligible_count,
            "data_label": ("synthetic_demonstration" if ctx.include_synthetic_questions
                           else "investor_questions"),
            "items": [g.summary() for g in a.triggered],
            "all_groups": [{k: v for k, v in g.summary().items() if k != "occurrence_ids"}
                           for g in a.groups]}


def _gate_event(status: str) -> dict[str, Any]:
    decision = ("awaiting_human_approval" if status == RunStatus.AWAITING_APPROVAL.value
                else "nothing_to_approve")
    return _ev(WeeklyStage.APPROVAL_GATE, decision, codes=["no_external_action"])


def _guarded(fn: Callable[[WeeklyState], dict[str, Any]]) -> Callable[[WeeklyState], dict[str, Any]]:
    def node(state: WeeklyState) -> dict[str, Any]:
        return guard_agent_state(fn(state))  # privacy validation before every state transition
    node.__name__ = fn.__name__
    return node


# ================================================================== structural models
def _pulse_model(ctx: WeeklyContext) -> WeeklyPulse:
    assert ctx.content is not None and ctx.rendered is not None and ctx.clustering is not None
    c = ctx.content
    return WeeklyPulse(
        pulse_id=stable_id("pls", ctx.run_id), run_id=ctx.run_id, revision=1,
        dataset_kind=ctx.mode, iso_week=c.iso_week, period_label=c.period_label,
        themes=[Theme(theme_id=t.theme_id, rank=t.rank, label=t.label,
                      description=t.description, review_ids=list(t.review_ids))
                for t in ctx.clustering.themes],
        quotes=[ReviewQuote(review_id=q.review_id, theme_id=q.theme_id, text=q.text)
                for q in c.quotes],
        action_ideas=[ProductActionIdea(theme_id=a.theme_id, text=a.text) for a in c.actions],
        repeated_questions=[], body_markdown=ctx.rendered.body_markdown, created_at=utc_now())


def explainer_model(d: explainer_mod.ExplainerDraft, explainer_id: str, run_id: str
                    ) -> CanonicalExplainer:
    return CanonicalExplainer(
        explainer_id=explainer_id, topic_key=d.topic_key, revision=1,
        status="in_review", bullets=d.bullets,
        sources=[EvidenceReference(source_id=s.source_id, source_revision=s.source_revision,
                                   official_url=s.official_url, title=s.title)
                 for s in d.sources],
        created_at=utc_now(), title=d.title, summary=d.summary,
        factual_topic=d.factual_topic.value, scheme_id=d.scheme_id, plan_type=d.plan_type,
        run_id=run_id, confusion_id=d.confusion_id, related_review_ids=d.related_review_ids,
        sources_last_checked={s.source_id: s.last_checked for s in d.sources})


# ================================================================== result assembly
def _findings(review: reviewer_mod.WeeklyReview | None, revision: int | None
              ) -> list[dict[str, Any]]:
    if review is None:
        return []
    return [{"finding_id": new_id("wfd"), "artifact": review.artifact, "revision": revision,
             "check": check, "passed": False, "severity": sev, "code": code}
            for check, code, sev in review.findings]


def _build_result(ctx: WeeklyContext, state: WeeklyState) -> WeeklyResult:
    sel = ctx.selection
    assert sel is not None
    trace = list(state.get("trace", []))
    if not state.get("sufficient"):
        reason = state.get("insufficient_reason") or IncompleteReason.INSUFFICIENT_REVIEWS.value
        return WeeklyResult(
            run_id=ctx.run_id, status=RunStatus.INSUFFICIENT_DATA.value,
            eligible_review_count=sel.eligible_count, insufficient_reason=reason,
            pulse_outcome="incomplete", pulse_incomplete_reason=reason,
            explainer_outcome="not_applicable", llm_requests=_llm_requests(ctx), trace=trace,
            run_reviews=[(r.review_id, r.review_id not in sel.exclusions,
                          sel.exclusions.get(r.review_id), None, False) for r in sel.reviews],
            explainer_outcome_row={"outcome": "not_applicable",
                                   "reason_codes": ["insufficient_data"]},
            question_analysis=ctx.question_analysis)
    cl = ctx.clustering
    assert cl is not None
    theme_by_key = {t.key: t for t in cl.themes}
    run_reviews = []
    for r in sel.reviews:
        if r.review_id in sel.exclusions:
            run_reviews.append((r.review_id, False, sel.exclusions[r.review_id], None, False))
            continue
        a = cl.assignments.get(r.review_id)
        t = theme_by_key.get(a.theme_key) if a else None
        run_reviews.append((r.review_id, True, None, t.theme_id if t else None, t is None))
    confusion_ids = set()
    if ctx.confusion and ctx.confusion.selected:
        confusion_ids = set(ctx.confusion.selected.theme_ids)
    themes = [ThemeRow(
        theme_id=t.theme_id, rank=t.rank, key=t.key, label=t.label, description=t.description,
        review_ids=t.review_ids, low_rating_count=t.low_rating_count,
        signal_terms=t.signal_terms, method=cl.method, is_confusion=t.theme_id in confusion_ids,
        matched_terms={rid: cl.assignments[rid].matched_terms for rid in t.review_ids})
        for t in cl.themes]
    confusions = [{
        "confusion_id": c.confusion_id, "category": c.category, "description": c.description,
        "factual_topic": c.factual_topic.value if c.factual_topic else None,
        "review_ids": list(c.review_ids), "theme_ids": list(c.theme_ids), "kinds": c.kinds,
        "candidate_source_ids": list(c.candidate_source_ids),
        "evidence_sufficient": c.evidence_sufficient,
        "selected": ctx.confusion is not None and c is ctx.confusion.selected,
    } for c in (ctx.confusion.recurring if ctx.confusion else [])]

    pulse_row = None
    pulse_outcome = state.get("pulse_outcome", "incomplete")
    incomplete_reason = state.get("pulse_incomplete_reason") or None
    findings = _findings(ctx.pulse_review, 1)
    if pulse_outcome == "completed" and ctx.pulse_review is not None and ctx.pulse_review.passed:
        assert ctx.rendered is not None and ctx.content is not None
        body = ctx.rendered.body_markdown
        structured = {
            "iso_week": ctx.content.iso_week, "dataset_kind": ctx.mode.value,
            "period_label": ctx.content.period_label, "input_review_count": sel.input_count,
            "eligible_review_count": sel.eligible_count, "clustering_method": cl.method,
            "themes": [{"theme_id": t.theme_id, "key": t.key, "rank": t.rank,
                        "review_count": t.review_count} for t in cl.themes],
            "unclassified_review_count": len(cl.unclassified),
            "confusion": ({"confusion_id": ctx.content.confusion.confusion_id,
                           "category": ctx.content.confusion.category,
                           "review_count": ctx.content.confusion.review_count}
                          if ctx.content.confusion else None),
            "quotes": [{"review_id": q.review_id, "theme_id": q.theme_id, "start": q.start,
                        "end": q.end} for q in ctx.quotes],
            "actions": [{"theme_id": a.theme_id, "action_key": a.action_key,
                         "evidence_review_ids": list(a.evidence_review_ids),
                         "label": "proposal"} for a in ctx.actions],
            "recurring_investor_questions": question_structured(ctx),
            "word_count": ctx.rendered.word_count, "detail_level": ctx.rendered.detail_level,
            "action_generation": state.get("action_generation"),
        }
        pulse_row = PulseRow(
            pulse_id=stable_id("pls", ctx.run_id), revision=1, body_markdown=body,
            word_count=ctx.rendered.word_count, content_sha256=content_sha256(body),
            structured=structured, generation=f"{cl.method}+{state.get('action_generation')}",
            quotes=[{"review_id": q.review_id, "theme_id": q.theme_id, "text": q.text,
                     "start": q.start, "end": q.end,
                     "review_text_sha256": q.review_text_sha256} for q in ctx.quotes],
            actions=[{"theme_id": a.theme_id, "text": a.text, "action_key": a.action_key,
                      "evidence_review_ids": a.evidence_review_ids} for a in ctx.actions])
    elif pulse_outcome == "completed":
        pulse_outcome, incomplete_reason = "incomplete", IncompleteReason.VALIDATION_FAILED.value

    explainer_rows: list[ExplainerRow] = []
    topic_rows: list[dict[str, Any]] = []
    for pos, (cand, res) in enumerate(ctx.explainer_attempts, start=1):
        base = {"position": pos, "origin": cand.origin, "confusion_id": cand.review_confusion_id,
                "question_group_ids": list(cand.question_group_ids)}
        if isinstance(res, explainer_mod.ExplainerBlocked):
            topic_rows.append({**base, "outcome": "blocked", "topic_key": res.topic_key,
                               "reason_codes": [res.reason, *res.codes],
                               "available_source_ids": list(res.available_source_ids)})
            continue
        row, erow, extra = _explainer_result(ctx, cand, res)
        findings += extra
        topic_rows.append({**base, **row})
        if erow is not None:
            explainer_rows.append(erow)
    if topic_rows:
        first = topic_rows[0]  # the highest-priority topic stays the run's primary outcome
        outcome_row: dict[str, Any] = {
            "outcome": first["outcome"], "topic_key": first["topic_key"],
            "confusion_id": first["confusion_id"], "explainer_id": first.get("explainer_id"),
            "explainer_revision": first.get("explainer_revision"),
            "reason_codes": first["reason_codes"],
            "available_source_ids": first["available_source_ids"]}
        explainer_outcome = first["outcome"]
    else:
        outcome_row = {"outcome": "not_applicable",
                       "reason_codes": ["no_recurring_confusion_or_question"]}
        explainer_outcome = "not_applicable"
    pulse_ok = pulse_row is not None
    if pulse_ok or explainer_rows:
        status = RunStatus.AWAITING_APPROVAL.value
    else:
        status = RunStatus.BLOCKED.value
    return WeeklyResult(
        run_id=ctx.run_id, status=status, eligible_review_count=sel.eligible_count,
        clustering_method=cl.method, pulse_outcome="completed" if pulse_ok else "incomplete",
        pulse_incomplete_reason=None if pulse_ok else (incomplete_reason or "validation_failed"),
        explainer_outcome=explainer_outcome, llm_requests=_llm_requests(ctx), trace=trace,
        run_reviews=run_reviews, themes=themes, confusions=confusions, pulse=pulse_row,
        explainer=explainer_rows[0] if explainer_rows else None, explainers=explainer_rows,
        explainer_topics=topic_rows, explainer_outcome_row=outcome_row, findings=findings,
        question_analysis=ctx.question_analysis)


def _explainer_result(ctx: WeeklyContext, cand: explainer_mod.ExplainerCandidate,
                      e: explainer_mod.ExplainerDraft
                      ) -> tuple[dict[str, Any], ExplainerRow | None, list[dict[str, Any]]]:
    explainer_id = stable_id("cex", e.topic_key, ctx.run_id)
    findings = _findings(ctx.explainer_review, 1)
    passed = ctx.explainer_review is not None and ctx.explainer_review.passed
    model_ok = True
    if passed:
        try:
            explainer_model(e, explainer_id, ctx.run_id)
        except ValueError:
            model_ok = False
            findings.append({"finding_id": new_id("wfd"), "artifact": "explainer",
                             "revision": 1, "check": "grounding", "passed": False,
                             "severity": "blocking", "code": "explainer_model_invalid"})
    if not (passed and model_ok):
        codes = (ctx.explainer_review.codes if ctx.explainer_review else []) or [
            "explainer_model_invalid"]
        return ({"outcome": "blocked", "topic_key": e.topic_key,
                 "reason_codes": ["validation_failed", *codes],
                 "available_source_ids": [x.source_id for x in e.sources]}, None, findings)
    text = e.render()
    row = ExplainerRow(
        explainer_id=explainer_id, revision=1, topic_key=e.topic_key,
        factual_topic=e.factual_topic.value, title=e.title, summary=e.summary,
        bullets=e.bullets, content_sha256=content_sha256(text), scheme_id=e.scheme_id,
        plan_type=e.plan_type.value if e.plan_type else None,
        confusion_id=cand.review_confusion_id, related_review_ids=e.related_review_ids,
        sources=[{"source_id": x.source_id, "source_revision": x.source_revision,
                  "official_url": x.official_url,
                  "last_checked": x.last_checked.isoformat()} for x in e.sources],
        claims=[{"bullet_index": c.bullet_index, "chunk_id": c.chunk_id,
                 "source_id": c.source_id, "source_revision": c.source_revision,
                 "start": c.start, "end": c.end} for c in e.claims],
        origin=cand.origin, question_group_ids=list(cand.question_group_ids))
    return ({"outcome": "completed", "topic_key": e.topic_key, "explainer_id": explainer_id,
             "explainer_revision": 1, "reason_codes": [],
             "available_source_ids": [x.source_id for x in e.sources]}, row, findings)


def _llm_requests(ctx: WeeklyContext) -> int:
    return ctx.llm.usage.requests if ctx.llm is not None else 0


@dataclass(frozen=True)
class WeeklyGraphRun:
    run_id: str
    status: str
    trace: list[dict[str, Any]]
    pulse_body: str
    pulse_word_count: int
    pulse_outcome: str
    explainer_outcome: str


def run_weekly_graph(ctx: WeeklyContext) -> WeeklyGraphRun:
    graph = build_weekly_graph(ctx)
    final = graph.invoke(guard_agent_state({"run_id": ctx.run_id, "trace": []}),
                         config={"recursion_limit": recursion_limit()})
    return WeeklyGraphRun(
        run_id=ctx.run_id, status=final.get("status", ""), trace=final.get("trace", []),
        pulse_body=final.get("pulse_body", "") if final.get("pulse_outcome") == "completed" else "",
        pulse_word_count=final.get("pulse_word_count", 0),
        pulse_outcome=final.get("pulse_outcome", ""),
        explainer_outcome=final.get("explainer_outcome", ""))
