"""Canonical Explainer Agent (Phase 5).

For the recurring confusion selected from the week's reviews, build a factual explainer from the
registered, verified official corpus — never from reviews. Reviews only establish that the
confusion exists.

Pipeline (deterministic; no LLM, so bullets are verbatim official sentences):

1. The confusion must have a factual topic covered by the registered corpus; otherwise the result
   is a **blocked** explainer with the reason code (e.g. no registered source covers equity
   brokerage or trading-account withdrawals).
2. Candidate sources: registered, *verified*, **non-scheme** official sources whose indexed chunks
   are tagged with the topic, and whose last check is within ``SOURCE_FRESHNESS_DAYS``. Fewer than
   two → blocked. Generic regulator/AMFI guidance is never used as a scheme-specific fact.
3. Retrieval reuses the Agentic RAG components: :class:`HybridRetriever` with an exact pre-scoring
   filter (one source and the topic at a time) and the extractive sentence units of
   :mod:`groww_capstone.rag.drafting`.
4. Bullets are verbatim evidence units on the topic: no illustrative examples, no numbers without
   units, no advice/comparison/return language, no links, nothing a privacy scan flags.
5. **Each** of the two sources must contribute at least one on-topic bullet; a second source is
   never added just to satisfy the two-link rule (→ blocked ``insufficient_relevant_sources``).
6. At most :data:`MAX_BULLETS` bullets, each with claim-level evidence (chunk, source revision,
   snapshot offsets). The explainer is created **pending approval** (``in_review``); nothing here
   approves anything.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from groww_capstone.feedback.confusion import Confusion
from groww_capstone.knowledge.chunking import Chunk
from groww_capstone.knowledge.facts import FACT_RE, ILLUSTRATIVE_RE, TOPIC_PATTERNS
from groww_capstone.knowledge.index import LoadedIndex
from groww_capstone.knowledge.retrieval import HybridRetriever, RetrievalFilter, lex_tokens
from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.models.common import find_urls
from groww_capstone.models.domain import MAX_EXPLAINER_BULLETS
from groww_capstone.models.enums import FactTopic, PlanType
from groww_capstone.privacy.detector import default_service
from groww_capstone.rag.canonical import topic_key
from groww_capstone.rag.drafting import _units
from groww_capstone.rag.grounding import ADVICE_LANGUAGE
from groww_capstone.rag.scope import (
    COMPARISON,
    INJECTION,
    PERFORMANCE,
    RECOMMEND,
    RETURN_CALC,
    RETURN_PREDICT,
)
from groww_capstone.rag.topics import KYC_DOCS_RX, topic_matches
from groww_capstone.timeutils import parse_utc, to_ist

MAX_BULLETS = 4  # ≤ MAX_EXPLAINER_BULLETS (6); four keeps the explainer short and focused
assert MAX_BULLETS <= MAX_EXPLAINER_BULLETS
MIN_BULLET_WORDS, MAX_BULLET_WORDS = 8, 55
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_DIGIT_RUN = re.compile(r"\d+(?:[.,]\d+)*")

TITLES: dict[FactTopic, str] = {
    FactTopic.KYC: "KYC for mutual fund investors: what the official guidance says",
    FactTopic.EXPENSE_RATIO: "Mutual fund expense ratio (TER): what it means",
    FactTopic.EXIT_LOAD: "Exit load and redemption price: what the official guidance says",
    FactTopic.REDEMPTION: "Mutual fund redemption: what the official guidance says",
}
QUERIES: dict[FactTopic, str] = {
    FactTopic.KYC: "KYC documents proof of identity proof of address verification process",
    FactTopic.EXPENSE_RATIO: "total expense ratio TER expenses charged scheme net assets NAV",
    FactTopic.EXIT_LOAD: "exit load redemption price applicable NAV",
    FactTopic.REDEMPTION: "redemption cut-off time applicable NAV",
}
#: Facet emphasis per confusion category (the explainer must answer the confusion asked).
FACETS: dict[str, re.Pattern[str]] = {"kyc_documents": KYC_DOCS_RX}


@dataclass
class ExplainerKnowledge:
    registry: SourceRegistry
    index: LoadedIndex | None
    retriever: HybridRetriever | None
    freshness_days: int = 30
    now: Callable[[], datetime] = field(default=lambda: datetime.now().astimezone())

    @property
    def source_meta(self) -> dict[str, dict[str, Any]]:
        return {s["source_id"]: s for s in self.index.manifest["sources"]} if self.index else {}

    def chunk(self, chunk_id: str) -> Chunk | None:
        return self.index.by_id(chunk_id) if self.index else None


@dataclass(frozen=True)
class BulletClaim:
    bullet_index: int
    chunk_id: str
    source_id: str
    source_revision: int
    start: int
    end: int


@dataclass(frozen=True)
class ExplainerSource:
    source_id: str
    source_revision: int
    official_url: str
    title: str
    last_checked: date  # IST date of the last successful verification
    scheme_id: str | None
    plan_type: str


@dataclass
class ExplainerDraft:
    """Candidate explainer (unapproved). Reviewed by :mod:`.reviewer` before persistence."""

    topic_key: str
    factual_topic: FactTopic
    title: str
    summary: str
    bullets: list[str]
    claims: list[BulletClaim]
    sources: list[ExplainerSource]
    confusion_id: str
    confusion_category: str
    related_review_ids: list[str]
    scheme_id: str | None = None
    plan_type: PlanType | None = None
    status: str = "in_review"
    approved: bool = False

    def render(self) -> str:
        lines = [self.title, ""]
        lines += [f"- {b}" for b in self.bullets]
        lines += ["", "Official sources:"]
        lines += [f"{i}. {s.title}: {s.official_url} (last checked {s.last_checked.isoformat()})"
                  for i, s in enumerate(self.sources, start=1)]
        return "\n".join(lines)


@dataclass(frozen=True)
class ExplainerBlocked:
    topic_key: str
    reason: str  # BlockedExplainer.reason literal
    codes: tuple[str, ...]
    confusion_id: str | None
    available_source_ids: tuple[str, ...] = ()


def topic_sources(knowledge: ExplainerKnowledge) -> dict[FactTopic, tuple[str, ...]]:
    """Verified, non-scheme official sources per topic (from the index), for confusion records."""
    if knowledge.index is None:
        return {}
    meta = knowledge.source_meta
    out: dict[FactTopic, set[str]] = {}
    for c in knowledge.index.chunks:
        if c.scheme_id is not None or meta.get(c.source_id, {}).get(
                "verification_status") != "verified":
            continue
        if knowledge.registry.get(c.source_id) is None:
            continue
        for t in c.topics:
            try:
                out.setdefault(FactTopic(t), set()).add(c.source_id)
            except ValueError:
                continue
    return {k: tuple(sorted(v)) for k, v in out.items()}


def numbers_have_units(text: str) -> bool:
    masked = FACT_RE.sub(" ", text)
    masked = _YEAR.sub(" ", masked)
    return not _DIGIT_RUN.search(masked)


def bullet_language_codes(text: str) -> list[str]:
    codes = []
    for rx, code in ((ADVICE_LANGUAGE, "advice_language"), (RECOMMEND, "recommendation_language"),
                     (COMPARISON, "comparison_language"), (PERFORMANCE, "performance_language"),
                     (RETURN_CALC, "return_calculation_language"),
                     (RETURN_PREDICT, "return_prediction_language")):
        if rx.search(text):
            codes.append(code)
    return codes


def _usable(unit: str, topic: FactTopic) -> bool:
    words = len(unit.split())
    return (MIN_BULLET_WORDS <= words <= MAX_BULLET_WORDS and len(unit) <= 300
            and topic_matches(unit, topic) and not ILLUSTRATIVE_RE.search(unit)
            and numbers_have_units(unit) and not bullet_language_codes(unit)
            and not find_urls(unit) and not INJECTION.search(unit)
            and not default_service.contains_sensitive(unit))


def _offsets(chunk: Chunk, unit: str) -> tuple[int, int] | None:
    """Snapshot offsets of a unit. Units join lines with a space, so whitespace is matched
    flexibly; every other character must match exactly."""
    core = unit.rstrip(".")
    words = core.split()
    if not words:
        return None
    m = re.search(r"\s+".join(re.escape(w) for w in words), chunk.text)
    if m is None:
        return None
    return chunk.start + m.start(), chunk.start + m.end()


def generate(confusion: Confusion | None, knowledge: ExplainerKnowledge
             ) -> ExplainerDraft | ExplainerBlocked | None:
    """``None`` when there is no recurring confusion (explainer not applicable)."""
    if confusion is None:
        return None
    if confusion.factual_topic is None:
        return ExplainerBlocked(f"general.{confusion.category}", "missing_official_sources",
                                (confusion.reason_code or "no_factual_topic",),
                                confusion.confusion_id)
    topic = confusion.factual_topic
    key = topic_key(None, topic.value)
    if knowledge.index is None or knowledge.retriever is None:
        return ExplainerBlocked(key, "no_index", ("index_unavailable",), confusion.confusion_id)
    meta = knowledge.source_meta
    now = knowledge.now()
    fresh: list[str] = []
    stale: list[str] = []
    for sid in topic_sources(knowledge).get(topic, ()):
        m = meta[sid]
        checked = parse_utc(m["last_checked_at"])
        (fresh if now - checked <= timedelta(days=knowledge.freshness_days) else stale).append(sid)
    if len(fresh) < 2:
        reason = "source_stale" if stale and len(fresh + stale) >= 2 else "missing_official_sources"
        return ExplainerBlocked(key, reason, ("fewer_than_two_fresh_verified_sources",),
                                confusion.confusion_id, tuple(fresh))

    facet = FACETS.get(confusion.category)
    query = QUERIES.get(topic, topic.value.replace("_", " "))
    qterms = set(lex_tokens(query))
    per_source: dict[str, list[tuple[float, str, Chunk]]] = {}
    for sid in fresh:
        res = knowledge.retriever.retrieve(query, top_k=6, filters=RetrievalFilter(
            source_ids=frozenset({sid}), scheme_ids=frozenset({None}),
            topics=frozenset({topic.value})))
        scored = []
        for hit in res.hits:
            for unit in _units(hit.chunk):
                if not _usable(unit, topic) or _offsets(hit.chunk, unit) is None:
                    continue
                score = hit.hybrid + 0.3 * len(set(lex_tokens(unit)) & qterms)
                rx = TOPIC_PATTERNS.get(topic)
                if rx is not None and rx.search(unit):
                    score += 1.0
                if facet is not None and facet.search(unit):
                    score += 2.0
                scored.append((score, unit, hit.chunk))
        scored.sort(key=lambda x: (-x[0], x[2].chunk_id, x[1]))
        if scored:
            per_source[sid] = scored
    ranked_sources = sorted(per_source, key=lambda s: (-per_source[s][0][0], s))
    if len(ranked_sources) < 2:
        return ExplainerBlocked(key, "missing_official_sources",
                                ("insufficient_relevant_sources",), confusion.confusion_id,
                                tuple(ranked_sources))
    chosen = ranked_sources[:2]
    picks: list[tuple[float, str, Chunk]] = [per_source[s][0] for s in chosen]
    pool = sorted((x for s in chosen for x in per_source[s][1:]), key=lambda x: -x[0])
    for cand in pool:
        if len(picks) >= MAX_BULLETS:
            break
        if all(cand[1] != p[1] for p in picks):
            picks.append(cand)
    if facet is not None and not any(facet.search(p[1]) for p in picks):
        return ExplainerBlocked(key, "missing_official_sources", ("facet_not_covered",),
                                confusion.confusion_id, tuple(chosen))
    order = {s: i for i, s in enumerate(chosen)}
    picks.sort(key=lambda p: (order[p[2].source_id], p[2].start, p[2].text.find(p[1].rstrip("."))))

    sources = []
    for sid in chosen:
        reg = knowledge.registry.require(sid)
        m = meta[sid]
        sources.append(ExplainerSource(
            source_id=sid, source_revision=int(m["revision"]), official_url=reg.official_url,
            title=reg.title, last_checked=to_ist(parse_utc(m["last_checked_at"])).date(),
            scheme_id=reg.scheme_id, plan_type=reg.plan_type.value))
    claims = []
    bullets = []
    for i, (_, unit, chunk) in enumerate(picks):
        start, end = _offsets(chunk, unit)  # type: ignore[misc]
        bullets.append(unit)
        claims.append(BulletClaim(i, chunk.chunk_id, chunk.source_id, chunk.source_revision,
                                  start, end))
    return ExplainerDraft(
        topic_key=key, factual_topic=topic, title=TITLES.get(topic, topic.value.title()),
        summary=("Official guidance relevant to a recurring confusion reported in this week's "
                 "reviews. Educational information only, not advice."),
        bullets=bullets, claims=claims, sources=sources, confusion_id=confusion.confusion_id,
        confusion_category=confusion.category, related_review_ids=list(confusion.review_ids),
    )


# ================================================================== Phase 6: explainer candidates
ORIGIN_REVIEWS = "review_confusion"
ORIGIN_QUESTIONS = "recurring_questions"
ORIGIN_BOTH = "both"
MAX_EXPLAINER_CANDIDATES = 3


@dataclass(frozen=True)
class ExplainerCandidate:
    """One topic the Canonical Explainer Agent may explain, in priority order.

    A recurring question group is evidence that investors are *confused*, never evidence of a
    financial fact: the facts still come only from registered, verified official sources."""

    origin: str
    confusion: Confusion  # the review confusion, or a question-derived stand-in (same contract)
    review_confusion_id: str | None
    question_group_ids: tuple[str, ...] = ()
    pre_blocked: ExplainerBlocked | None = None

    @property
    def topic_key(self) -> str:
        if self.pre_blocked is not None:
            return self.pre_blocked.topic_key
        t = self.confusion.factual_topic
        return topic_key(None, t.value) if t else f"general.{self.confusion.category}"


def question_confusion(group: Any, sources: dict[FactTopic, tuple[str, ...]]) -> Confusion:
    """A confusion record derived from a triggered question group (category from its facet)."""
    category = "kyc_documents" if group.facet == "kyc.documents" else f"question_{group.facet}"
    try:
        topic: FactTopic | None = FactTopic(group.topic)
    except ValueError:
        topic = None
    if topic is FactTopic.GENERAL:
        topic = None
    cands = sources.get(topic, ()) if topic else ()
    return Confusion(
        confusion_id=group.group_id, category=category,
        description="Investors repeatedly asked this question (counted occurrences; not a fact).",
        review_ids=(), theme_ids=(), kinds={}, factual_topic=topic,
        candidate_source_ids=tuple(cands), evidence_sufficient=topic is not None and len(cands) >= 2,
        reason_code=None if topic else "no_factual_topic")


def explainer_candidates(review_confusion: Confusion | None, triggered_groups: Sequence[Any],
                         sources: dict[FactTopic, tuple[str, ...]],
                         limit: int = MAX_EXPLAINER_CANDIDATES) -> list[ExplainerCandidate]:
    """Priority: the most-reported review confusion first (merged with general question groups on
    the same factual topic → origin ``both``), then triggered question groups in rank order."""
    out: list[ExplainerCandidate] = []
    used: set[str] = set()
    if review_confusion is not None:
        merged = tuple(g.group_id for g in triggered_groups
                       if g.scheme_id is None and review_confusion.factual_topic is not None
                       and g.topic == review_confusion.factual_topic.value)
        used |= set(merged)
        out.append(ExplainerCandidate(ORIGIN_BOTH if merged else ORIGIN_REVIEWS, review_confusion,
                                      review_confusion.confusion_id, merged))
    keys = {c.topic_key for c in out}
    for g in triggered_groups:
        if g.group_id in used or len(out) >= limit:
            continue
        if g.scheme_id is not None:
            # Explainers use general official guidance; a scheme fact needs two official sources
            # for that exact scheme and plan, which the registered corpus does not have.
            key = topic_key(g.scheme_id, g.topic)
            blocked = ExplainerBlocked(key, "missing_official_sources",
                                       ("scheme_specific_two_source_explainer_unavailable",), None)
            cand = ExplainerCandidate(ORIGIN_QUESTIONS, question_confusion(g, {}), None,
                                      (g.group_id,), blocked)
        else:
            cand = ExplainerCandidate(ORIGIN_QUESTIONS, question_confusion(g, sources), None,
                                      (g.group_id,))
        if cand.topic_key in keys:
            continue
        keys.add(cand.topic_key)
        out.append(cand)
    return out
