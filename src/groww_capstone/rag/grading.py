"""Deterministic evidence grading (Phase 3).

Similarity is only one input. A chunk is usable evidence only if **every** applicable check passes:

* relevance  — dense similarity ≥ ``min_score`` (calibrated; docs/retrieval-evaluation.md);
* scheme     — the chunk belongs to the requested scheme (a wrong scheme fails at any similarity);
* plan       — for plan-specific topics, the plan is the requested one *and* the page states it;
* topic      — the chunk is tagged with the requested topic;
* numeric    — for value topics, the chunk states a non-illustrative value **with a unit**;
* conditions — exit-load evidence keeps its conditions;
* verified   — the source is verified (not failed) and fresh (last checked within the window);
* citation   — the chunk's URL is exactly the registered URL of its source.

Contradictory values for the same topic and unit across passing chunks block an answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from groww_capstone.knowledge.chunking import Chunk
from groww_capstone.knowledge.facts import (
    _CONDITION_RE,
    TOPIC_PATTERNS,
    NumericFact,
    extract_field_fact,
    extract_numeric_facts,
)
from groww_capstone.knowledge.retrieval import Hit, lex_tokens
from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.models.enums import FactTopic
from groww_capstone.rag.models import EvidenceRequirement, RetrievalPlan, RetryStrategy
from groww_capstone.timeutils import parse_utc


def chunk_facts(chunk: Chunk) -> list[NumericFact]:
    facts: list[NumericFact] = []
    for line in chunk.text.split("\n"):
        field_fact = extract_field_fact(line, offset=0, section=chunk.section,
                                        scheme_id=chunk.scheme_id, plan_type=chunk.plan_type)
        if field_fact is not None:
            facts.append(field_fact)
        else:
            facts.extend(extract_numeric_facts(line, offset=0, section=chunk.section,
                                               scheme_id=chunk.scheme_id,
                                               plan_type=chunk.plan_type))
    return facts


def topic_facts(chunk: Chunk, topic: FactTopic) -> list[NumericFact]:
    rx = TOPIC_PATTERNS.get(topic)
    if rx is None:
        return []
    return [f for f in chunk_facts(chunk) if rx.search(f.excerpt + " " + f.section)]


@dataclass
class EvidenceGrade:
    hit: Hit
    codes: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.codes

    @property
    def chunk(self) -> Chunk:
        return self.hit.chunk


@dataclass
class GradeReport:
    grades: list[EvidenceGrade]
    selected: list[EvidenceGrade]
    contradictory: bool = False
    retry: RetryStrategy | None = None
    terminal_reason: str | None = None

    @property
    def sufficient(self) -> bool:
        return bool(self.selected) and not self.contradictory

    def failure_codes(self) -> list[str]:
        return sorted({c for g in self.grades for c in g.codes})


def _norm(value: str) -> float | None:
    try:
        return float(value.replace(",", ""))
    except ValueError:
        return None


#: Words that carry no topical meaning for coverage purposes.
_GENERIC_TERMS = frozenset(lex_tokens(
    "mutual fund funds scheme schemes hdfc plan plans direct regular investor investors invest "
    "investment what how why when which who does is are the a an of for in on to my me i"))
LEXICAL_COVERAGE_MIN = 0.6


def lexical_coverage(question: str, chunk: Chunk) -> float:
    terms = {t for t in lex_tokens(question) if t not in _GENERIC_TERMS}
    if not terms:
        return 0.0
    chunk_terms = set(lex_tokens(chunk.section + " " + chunk.text))
    return len(terms & chunk_terms) / len(terms)


def grade_evidence(
    hits: list[Hit], plan: RetrievalPlan, *, registry: SourceRegistry,
    source_meta: dict[str, dict[str, Any]], min_score: float, freshness_days: int,
    now: datetime, tried: set[RetryStrategy], question: str = "",
) -> GradeReport:
    reqs = set(plan.evidence_requirements)
    grades: list[EvidenceGrade] = []
    for hit in hits:
        c, codes = hit.chunk, []
        if hit.dense < min_score:
            codes.append("low_relevance")
        # No recognised in-scope topic: similarity is not evidence of relevance (measured:
        # off-corpus questions reach 0.77-0.82 dense). Require the chunk to cover the question.
        if plan.topic is FactTopic.GENERAL and lexical_coverage(question, c) < LEXICAL_COVERAGE_MIN:
            codes.append("low_lexical_coverage")
        if EvidenceRequirement.SCHEME_MATCH in reqs and c.scheme_id != plan.scheme_id:
            codes.append("wrong_scheme")
        if plan.scheme_id is None and c.scheme_id is not None and not plan.allow_scheme_definitions:
            codes.append("wrong_scheme")
        if c.source_id not in plan.candidate_source_ids:
            codes.append("source_not_planned")
        if EvidenceRequirement.PLAN_LABEL in reqs:
            if plan.plan is None or c.plan_type != plan.plan.value:
                codes.append("wrong_plan")
            elif c.plan_label_source is None:
                codes.append("plan_label_missing")
        if plan.topic is not FactTopic.GENERAL and plan.topic.value not in c.topics:
            codes.append("topic_mismatch")
        if EvidenceRequirement.NUMERIC_WITH_UNIT in reqs and "topic_mismatch" not in codes:
            facts = topic_facts(c, plan.topic)
            stated = [f for f in facts if f.unit != "unstated" and not f.illustrative]
            if not stated:
                if any(f.unit == "unstated" for f in facts):
                    codes.append("value_unit_unstated")
                elif facts and all(f.illustrative for f in facts):
                    codes.append("illustrative_only")
                else:
                    codes.append("no_numeric_value")
        if EvidenceRequirement.CONDITIONS_PRESERVED in reqs and "topic_mismatch" not in codes:
            topic_sentences = [s for s in re.split(r"(?<=[.!?])\s+|\n", c.text)
                               if TOPIC_PATTERNS[FactTopic.EXIT_LOAD].search(s)]
            if not any(_CONDITION_RE.search(s) for s in topic_sentences):
                codes.append("conditions_missing")
        meta = source_meta.get(c.source_id)
        if meta is None or meta.get("verification_status") not in ("verified",):
            codes.append("source_unverified")
        elif now - parse_utc(meta["last_checked_at"]) > timedelta(days=freshness_days):
            codes.append("source_stale")
        src = registry.get(c.source_id)
        if src is None or src.official_url != c.source_url:
            codes.append("citation_unavailable")
        grades.append(EvidenceGrade(hit, codes))

    passing = [g for g in grades if g.passed]
    selected: list[EvidenceGrade] = []
    if passing:
        best_source = passing[0].chunk.source_id  # hits are already ranked
        selected = [g for g in passing if g.chunk.source_id == best_source][:2]

    contradictory = False
    # Only a single scheme's value can contradict itself; general education legitimately states
    # several different figures (limits, thresholds) on one topic.
    if plan.scheme_id is not None and plan.topic in (
        FactTopic.EXIT_LOAD, FactTopic.LOCK_IN, FactTopic.MINIMUM_INVESTMENT,
        FactTopic.EXPENSE_RATIO, FactTopic.NAV,
    ) and len(passing) > 1:
        by_unit: dict[str, set[float]] = {}
        for g in passing:
            for f in topic_facts(g.chunk, plan.topic):
                v = _norm(f.value)
                if v is not None and not f.illustrative and f.unit != "unstated":
                    by_unit.setdefault(f.unit, set()).add(v)
        if plan.topic is not FactTopic.EXIT_LOAD:  # exit-load rules legitimately state 2 periods
            contradictory = any(len(vals) > 1 for vals in by_unit.values())
        if contradictory:
            selected = []

    report = GradeReport(grades, selected, contradictory)
    if report.sufficient or contradictory:
        return report
    codes = {c for g in grades for c in g.codes}
    # Codes that a different query can plausibly fix, in priority order.
    if not hits:
        options = [RetryStrategy.TOPIC_EXPANSION, RetryStrategy.WIDEN_SOURCES]
    else:
        topical = [g for g in grades if "topic_mismatch" not in g.codes
                   and "wrong_scheme" not in g.codes]
        if topical and all("value_unit_unstated" in g.codes for g in topical):
            report.terminal_reason = "value_unit_not_stated"
            return report
        options = []
        if "conditions_missing" in codes:
            options.append(RetryStrategy.CONDITIONS)
        if "plan_label_missing" in codes:
            options.append(RetryStrategy.PLAN_LABELLED)
        if "topic_mismatch" in codes or "low_relevance" in codes or "no_numeric_value" in codes:
            options.append(RetryStrategy.SECTION_TARGETED)
        options += [RetryStrategy.TOPIC_EXPANSION, RetryStrategy.WIDEN_SOURCES]
    report.retry = next((o for o in options if o not in tried), None)
    return report
