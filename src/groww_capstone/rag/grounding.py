"""Deterministic citation and grounding validation for factual draft candidates (Phase 3).

Number matching alone is never treated as proof. A draft passes only if:

* exactly one visible link, equal to the registered URL of the cited, verified source revision;
* the cited source belongs to the requested scheme and plan (wrong-scheme / wrong-plan citations
  fail);
* ≤ 3 sentences and a footer carrying the source's real last-checked date;
* every sentence is backed by a claim reference into a chunk of the cited source, and its content
  words are covered by that chunk's text (no unsupported additions);
* every number in the body appears in the cited evidence **with the same unit** (bare numbers whose
  unit the source does not state are rejected);
* material conditions and exceptions of the cited rule are kept;
* no advice, recommendation, comparison, or return language.
"""

from __future__ import annotations

import re
from datetime import date

from groww_capstone.knowledge.chunking import Chunk
from groww_capstone.knowledge.facts import _CONDITION_RE, _FACT_RE, TOPIC_PATTERNS
from groww_capstone.knowledge.retrieval import lex_tokens
from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.models.common import count_sentences, find_urls
from groww_capstone.models.enums import FactTopic, PlanType
from groww_capstone.rag.grading import chunk_facts

#: Words a drafter may add around verbatim evidence (attribution scaffolding only).
TEMPLATE_WORDS = frozenset(lex_tokens(
    "for the official scheme page lists according to direct plan regular plan fund hdfc states "
    "per as on"))
ADVICE_LANGUAGE = re.compile(
    r"(?i)\b(?:you should|we recommend|recommend\w*|better|best|ideal|suitable for you|good "
    r"investment|worth|outperform\w*|expected returns?|will (?:give|grow|earn)|guarantee\w*)\b")
_NEGATION = re.compile(r"(?i)\bno\b|\bnot\b|\bnil\b|\bexcept\b")
COVERAGE_MIN = 0.85


_SCAFFOLD = re.compile(
    r"^For [^:,]{3,80}(?:, the official scheme page (?:lists|states:)\s*|:\s*)")


def _ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _strip_scaffolding(sentence: str) -> str:
    return _SCAFFOLD.sub("", sentence).strip()


def split_body(body: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z(])", body.strip()) if s.strip()]


def _fact_pairs(text: str) -> set[tuple[str, str]]:
    pairs = set()
    for m in _FACT_RE.finditer(text):
        if m.group("pct"):
            pairs.add((m.group("pct").replace(",", ""), "percent"))
        elif m.group("bps"):
            pairs.add((m.group("bps").replace(",", ""), "bps"))
        elif m.group("amt"):
            pairs.add((m.group("amt").replace(",", ""), "inr"))
        elif m.group("dur"):
            pairs.add((m.group("dur").lower(), m.group("dur_unit").lower().rstrip("s")))
    return pairs


def validate_factual_draft(
    *, body: str, customer_text: str, footer: str, cited_source_id: str, cited_revision: int,
    claim_chunks: list[Chunk | None], evidence_chunks: list[Chunk], registry: SourceRegistry,
    scheme_id: str | None, plan: PlanType | None, topic: FactTopic, index_revision: int | None,
    last_checked: date | None, scheme_display_name: str | None = None,
) -> list[str]:
    codes: list[str] = []
    src = registry.get(cited_source_id)
    urls = find_urls(customer_text)
    if src is None:
        return ["unregistered_source"]
    if len(urls) != 1:
        codes.append("citation_count")
    elif urls[0] != src.official_url:
        codes.append("invented_or_unregistered_link")
    if index_revision is None or index_revision != cited_revision:
        codes.append("citation_revision_mismatch")
    if scheme_id is not None and src.scheme_id != scheme_id:
        codes.append("wrong_scheme_citation")
    if scheme_id is None and src.scheme_id is not None and topic in (
        FactTopic.EXPENSE_RATIO, FactTopic.EXIT_LOAD, FactTopic.LOCK_IN, FactTopic.MINIMUM_INVESTMENT
    ):
        codes.append("scheme_value_without_scheme")
    if plan is not None and src.scheme_id is not None and src.plan_type is not plan:
        codes.append("wrong_plan_citation")
    if count_sentences(body) > 3:
        codes.append("too_many_sentences")
    if last_checked is None or last_checked.isoformat() not in footer:
        codes.append("footer_date_mismatch")
    if ADVICE_LANGUAGE.search(body):
        codes.append("advice_language")

    sentences = split_body(body)
    if len(claim_chunks) != len(sentences):
        codes.append("claim_reference_mismatch")
    evidence_text = "\n".join(c.text for c in evidence_chunks if c.source_id == cited_source_id)
    evidence_tokens = set(lex_tokens(evidence_text))
    name_tokens = set(lex_tokens(scheme_display_name or ""))
    evidence_pairs = set()
    for c in evidence_chunks:
        if c.source_id == cited_source_id:
            evidence_pairs |= _fact_pairs(c.text)
            for f in chunk_facts(c):
                if f.unit == "unstated":
                    evidence_pairs.add((f.value.replace(",", ""), "unstated"))

    for i, sentence in enumerate(sentences):
        chunk = claim_chunks[i] if i < len(claim_chunks) else None
        if chunk is None or chunk.source_id != cited_source_id:
            codes.append("unsupported_claim")
            continue
        content = [t for t in lex_tokens(sentence)
                   if t not in TEMPLATE_WORDS and t not in name_tokens]
        if content:
            covered = sum(1 for t in content if t in evidence_tokens) / len(content)
            if covered < COVERAGE_MIN:
                codes.append("unsupported_claim")
        body_pairs = _fact_pairs(sentence)
        for pair in body_pairs:
            if pair not in evidence_pairs:
                codes.append("unsupported_number")
        unit_spans = [m.span() for m in _FACT_RE.finditer(sentence)]
        core = _ws(_strip_scaffolding(sentence)).rstrip(".")
        verbatim = bool(core) and core in _ws(evidence_text)
        unstated = {v for v, u in evidence_pairs if u == "unstated"}
        for m in re.finditer(r"\d+(?:[.,]\d+)*", sentence):
            inside = any(s <= m.start() < e for s, e in unit_spans)
            if inside:
                continue
            value = m.group(0).replace(",", "")
            # A bare number is acceptable only inside a verbatim evidence sentence (a formula,
            # a regulation number) and never when the source shows it without a unit.
            if value in unstated or not verbatim:
                codes.append("missing_unit")

    # material conditions and exceptions of the cited rule must be kept
    if topic is FactTopic.EXIT_LOAD:
        rule_sentences = [s for c in evidence_chunks if c.source_id == cited_source_id
                          for s in re.split(r"(?<=[.!?])\s+|\n", c.text)
                          if TOPIC_PATTERNS[FactTopic.EXIT_LOAD].search(s)]
        body_l = body.lower()
        for s in rule_sentences:
            if _NEGATION.search(s) and _fact_pairs(s) and not _NEGATION.search(body_l):
                codes.append("omitted_condition")
            if _CONDITION_RE.search(s) and _fact_pairs(s) & _fact_pairs(body):
                if not _CONDITION_RE.search(body):
                    codes.append("omitted_condition")
    return sorted(set(codes))
