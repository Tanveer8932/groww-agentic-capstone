"""Independent weekly output reviewer (Phase 5).

Deterministic and separate from the agents: it re-derives counts, rankings, quote provenance,
action traceability, grounding, citations, and privacy from the inputs instead of trusting the
agents' own bookkeeping. A failed review never yields an approvable artifact: the pulse becomes
*incomplete* and the explainer *blocked*, with safe finding codes persisted.

Reuses the investor reviewer's language rules (advice / recommendation / comparison / performance /
return-calculation patterns via :func:`groww_capstone.compliance.reviewer._language`) and the
grounding helpers (unit-aware numeric facts), rather than duplicating them.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from groww_capstone.compliance.reviewer import _Findings, _language
from groww_capstone.feedback.actions import validate_actions
from groww_capstone.feedback.confusion import Confusion
from groww_capstone.feedback.explainer import (
    ExplainerDraft,
    ExplainerKnowledge,
    bullet_language_codes,
    numbers_have_units,
)
from groww_capstone.feedback.explainer import FACETS as EXPLAINER_FACETS
from groww_capstone.feedback.pulse import (
    QUESTIONS_HEADING,
    QUESTIONS_NONE,
    QUESTIONS_SYNTHETIC,
    QUESTIONS_UNAVAILABLE,
    PulseContent,
    RenderedPulse,
    quote_display,
)
from groww_capstone.feedback.quotes import verify_quote
from groww_capstone.feedback.themes import LOW_RATINGS, UNCLASSIFIED, ClusteringResult
from groww_capstone.knowledge.facts import CONDITION_RE
from groww_capstone.knowledge.retrieval import lex_tokens
from groww_capstone.models.common import count_words, find_urls
from groww_capstone.models.domain import (
    EXPLAINER_SOURCE_LINKS,
    HISTORICAL_LABEL_PREFIX,
    MAX_EXPLAINER_BULLETS,
    MAX_PULSE_WORDS,
    MAX_THEMES,
    PULSE_QUOTES,
    TOP_THEMES,
    ReviewRecord,
)
from groww_capstone.models.enums import DatasetKind, FindingSeverity, ReviewerCheck
from groww_capstone.privacy.detector import default_service
from groww_capstone.rag.grounding import _fact_pairs
from groww_capstone.rag.topics import topic_matches
from groww_capstone.timeutils import parse_utc, to_ist

C = ReviewerCheck
BLOCKING = FindingSeverity.BLOCKING


@dataclass
class WeeklyReview:
    artifact: str  # "pulse" | "explainer"
    findings: list[tuple[str, str, str]] = field(default_factory=list)  # (check, code, severity)

    @property
    def passed(self) -> bool:
        return not any(sev == BLOCKING.value for _, _, sev in self.findings)

    @property
    def codes(self) -> list[str]:
        return [code for _, code, _ in self.findings]


def _collect(fs: _Findings, artifact: str) -> WeeklyReview:
    return WeeklyReview(artifact, [(f.check.value, f.code, f.severity.value) for f in fs.items])


# ================================================================== pulse
_NUM = re.compile(r"\d+")
_QUOTED = re.compile(r"…?\"[^\"]*\"…?")


def _allowed_numbers(c: PulseContent) -> set[str]:
    allowed = {str(n) for n in (c.input_count, c.eligible_count, c.theme_count,
                                c.unclassified_count, *range(0, 10))}
    allowed |= {str(t.review_count) for t in c.top_themes}
    if c.confusion is not None:
        allowed.add(str(c.confusion.review_count))
    if c.questions is not None:  # computed occurrence counts (and the threshold, 5)
        allowed |= {str(q.count) for q in c.questions.triggered}
        allowed |= {str(n) for n in range(len(c.questions.triggered) + 1)}
    allowed |= set(_NUM.findall(c.iso_week)) | set(_NUM.findall(c.period_label))
    return allowed


def review_pulse(c: PulseContent, rendered: RenderedPulse | None, clustering: ClusteringResult,
                 eligible: Sequence[ReviewRecord]) -> WeeklyReview:
    fs = _Findings()
    by_id = {r.review_id: r for r in eligible}
    # ---- themes: evidence, counts from assignments, no double counting, ranking
    if len(clustering.themes) > MAX_THEMES:
        fs.add(C.GROUNDING, "too_many_themes")
    recount: dict[str, set[str]] = {}
    for rid, a in clustering.assignments.items():
        if rid not in by_id:
            fs.add(C.GROUNDING, "assignment_unknown_review")
        elif a.theme_key != UNCLASSIFIED:
            recount.setdefault(a.theme_key, set()).add(rid)
    member_lists = [set(t.review_ids) for t in clustering.themes]
    if sum(len(m) for m in member_lists) != len(set().union(*member_lists) if member_lists else ()):
        fs.add(C.GROUNDING, "review_counted_twice")
    for t in clustering.themes:
        if not t.review_ids or any(i not in by_id for i in t.review_ids):
            fs.add(C.GROUNDING, "theme_without_evidence")
        if recount.get(t.key, set()) != set(t.review_ids):
            fs.add(C.NUMBERS_SUPPORTED, "theme_count_mismatch")
    expected = sorted(clustering.themes, key=lambda t: (
        -len(recount.get(t.key, ())),
        -sum(by_id[i].rating in LOW_RATINGS for i in recount.get(t.key, ()) if i in by_id), t.key))
    if [t.theme_id for t in expected] != [t.theme_id for t in clustering.themes] or \
            [t.rank for t in clustering.themes] != list(range(1, len(clustering.themes) + 1)):
        fs.add(C.GROUNDING, "theme_ranking_incorrect")
    if list(c.top_themes) != clustering.themes[:TOP_THEMES] or len(c.top_themes) != TOP_THEMES:
        fs.add(C.GROUNDING, "top_three_incorrect")
    # ---- quotes
    if len(c.quotes) != PULSE_QUOTES or len({q.review_id for q in c.quotes}) != PULSE_QUOTES:
        fs.add(C.GROUNDING, "quote_count")
    for q in c.quotes:
        for code in verify_quote(q, by_id.get(q.review_id), clustering):
            fs.add(C.PRIVACY if code == "quote_unsafe" else C.GROUNDING, code)
    # ---- actions
    for code in validate_actions(c.actions, c.top_themes):
        fs.add(C.ADVICE if code == "action_advice_language" else C.GROUNDING, code)
    # ---- rendered body
    if rendered is None:
        fs.add(C.SENTENCE_LIMIT, "word_limit_exceeded")
        return _collect(fs, "pulse")
    body = rendered.body_markdown
    if count_words(body) > MAX_PULSE_WORDS:
        fs.add(C.SENTENCE_LIMIT, "word_limit_exceeded")
    for q in c.quotes:
        r = by_id.get(q.review_id)
        if r is not None and body.count(quote_display(q, len(r.text))) != 1:
            fs.add(C.GROUNDING, "quote_not_rendered_verbatim")
    for t in c.top_themes:
        if f"{t.rank}. {t.label}: {t.review_count} reviews" not in body:
            fs.add(C.NUMBERS_SUPPORTED, "rendered_theme_count_mismatch")
    if c.mode is DatasetKind.HISTORICAL:
        if HISTORICAL_LABEL_PREFIX not in body or "not current" not in body:
            fs.add(C.FRESHNESS, "historical_label_missing")
    elif HISTORICAL_LABEL_PREFIX in body:
        fs.add(C.FRESHNESS, "live_data_labelled_historical")
    _check_question_section(fs, c, body)
    if default_service.scan_structure({"body": body, "quotes": [q.text for q in c.quotes],
                                       "actions": [a.text for a in c.actions]}).has_findings:
        fs.add(C.PRIVACY, "privacy_sensitive_output")
    if find_urls(body):
        fs.add(C.URL_ALLOWLIST, "link_in_pulse")
    outside = _QUOTED.sub(" ", body)
    _language(fs, outside)  # user quotes may say "best"; the pulse's own words may not advise
    allowed = _allowed_numbers(c)
    if any(n not in allowed for n in _NUM.findall(outside)):
        fs.add(C.NUMBERS_SUPPORTED, "unsupported_number_in_pulse")
    return _collect(fs, "pulse")


def _check_question_section(fs: _Findings, c: PulseContent, body: str) -> None:
    """The rendered recurring-question section matches the computed groups exactly."""
    if QUESTIONS_HEADING not in body:
        fs.add(C.GROUNDING, "investor_question_field_missing")
        return
    section = c.questions
    if section is None:
        if QUESTIONS_UNAVAILABLE not in body:
            fs.add(C.GROUNDING, "investor_question_field_missing")
        return
    if any(q.count < 5 for q in section.triggered):
        fs.add(C.NUMBERS_SUPPORTED, "question_below_threshold_in_pulse")
    if not section.triggered and QUESTIONS_NONE not in body:
        fs.add(C.GROUNDING, "question_section_mismatch")
    top = section.triggered[0] if section.triggered else None
    if top is not None and f"- {top.label}: {top.count} questions" not in body:
        fs.add(C.NUMBERS_SUPPORTED, "question_count_not_rendered")
    rendered = re.findall(r"^- (.+): (\d+) questions$", body, flags=re.MULTILINE)
    expected = {(q.label, str(q.count)) for q in section.triggered}
    if any(item not in expected for item in rendered):
        fs.add(C.NUMBERS_SUPPORTED, "question_count_not_computed")
    if section.demonstration != (QUESTIONS_SYNTHETIC in body):
        fs.add(C.FRESHNESS, "synthetic_question_label_mismatch")


# ================================================================== recurring investor questions
def review_question_analysis(analysis: object, storage: object, *, iso_week: str,
                             include_synthetic: bool) -> WeeklyReview:
    """Re-validate a frequency analysis against the persisted occurrence records.

    Independent of the grouping code: every group's opaque occurrence IDs are re-read from
    ``investor_questions`` and must exist, belong to the selected IST week, be frequency-eligible
    and in factual scope, be counted once, and be synthetic only in a labelled demonstration; the
    stored count must equal the distinct IDs and the trigger must equal ``count >= 5``; and the
    eligible occurrence set must not have changed since the analysis (fingerprint)."""
    from groww_capstone.feedback.question_frequency import FREQUENCY_THRESHOLD, fingerprint
    from groww_capstone.storage.question_frequency import scope_eligible

    fs = _Findings()
    a = analysis
    repo = storage.question_frequency  # type: ignore[attr-defined]
    current = repo.occurrences(iso_week, include_synthetic=include_synthetic)
    if fingerprint(current, include_synthetic) != a.fingerprint:  # type: ignore[attr-defined]
        fs.add(C.GROUNDING, "question_dataset_changed")
    seen: set[str] = set()
    for g in a.groups:  # type: ignore[attr-defined]
        ids = list(g.occurrence_ids)
        if len(ids) != len(set(ids)) or seen & set(ids):
            fs.add(C.NUMBERS_SUPPORTED, "question_counted_twice")
        seen |= set(ids)
        if g.count != len(set(ids)):
            fs.add(C.NUMBERS_SUPPORTED, "question_count_mismatch")
        if g.triggered != (len(set(ids)) >= FREQUENCY_THRESHOLD):
            fs.add(C.NUMBERS_SUPPORTED, "question_trigger_incorrect")
        rows = {r["occurrence_id"]: r for r in repo.occurrence_rows(ids)}
        for oid in ids:
            r = rows.get(oid)
            if r is None:
                fs.add(C.GROUNDING, "question_occurrence_unknown")
                continue
            if r["iso_week"] != iso_week:
                fs.add(C.GROUNDING, "question_occurrence_wrong_week")
            if not r["frequency_eligible"] or not scope_eligible(r):
                fs.add(C.GROUNDING, "question_occurrence_ineligible")
            if r["origin"] == "synthetic_fixture" and not include_synthetic:
                fs.add(C.FRESHNESS, "synthetic_question_in_real_analytics")
            if (r["topic"], r["factual_intent"] or r["topic"], r["scheme_id"] or "general",
                    r["plan_type"] or "unspecified") != tuple(g.partition):
                fs.add(C.GROUNDING, "question_partition_mismatch")
    if len(seen) != a.eligible_count:  # type: ignore[attr-defined]
        fs.add(C.NUMBERS_SUPPORTED, "question_total_mismatch")
    return _collect(fs, "pulse")


# ================================================================== explainer
def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(".")


def review_explainer(d: ExplainerDraft, confusion: Confusion, knowledge: ExplainerKnowledge,
                     now: datetime) -> WeeklyReview:
    fs = _Findings()
    reg = knowledge.registry
    meta = knowledge.source_meta
    if not 1 <= len(d.bullets) <= MAX_EXPLAINER_BULLETS:
        fs.add(C.SENTENCE_LIMIT, "bullet_count")
    urls = [s.official_url for s in d.sources]
    if len(d.sources) != EXPLAINER_SOURCE_LINKS or len(set(urls)) != EXPLAINER_SOURCE_LINKS \
            or len({s.source_id for s in d.sources}) != EXPLAINER_SOURCE_LINKS:
        fs.add(C.CITATION_COUNT, "citation_count")
    allowed_ids = {s.source_id for s in d.sources}
    for s in d.sources:
        registered = reg.get(s.source_id)
        if registered is None or not reg.is_approved_url(s.official_url) or \
                registered.official_url != s.official_url:
            fs.add(C.URL_ALLOWLIST, "unapproved_or_mismatched_url")
            continue
        m = meta.get(s.source_id)
        if m is None or m.get("verification_status") != "verified":
            fs.add(C.URL_ALLOWLIST, "citation_source_unverified")
            continue
        if int(m["revision"]) != s.source_revision:
            fs.add(C.URL_ALLOWLIST, "citation_revision_mismatch")
        checked = parse_utc(m["last_checked_at"])
        if to_ist(checked).date() != s.last_checked:
            fs.add(C.FRESHNESS, "last_checked_mismatch")
        if now - checked > timedelta(days=knowledge.freshness_days):
            fs.add(C.FRESHNESS, "source_stale")
        # scheme and plan identity
        if d.scheme_id is None and registered.scheme_id is not None:
            fs.add(C.SCHEME_MATCH, "scheme_source_in_general_explainer")
        if d.scheme_id is not None:
            if registered.scheme_id is None:
                fs.add(C.SCHEME_MATCH, "generic_source_for_scheme_fact")
            elif registered.scheme_id != d.scheme_id:
                fs.add(C.SCHEME_MATCH, "wrong_scheme")
            if d.plan_type is not None and registered.plan_type.value not in (
                    d.plan_type.value, "not_applicable"):
                fs.add(C.PLAN_MATCH, "wrong_plan")
        if s.scheme_id != registered.scheme_id or s.plan_type != registered.plan_type.value:
            fs.add(C.SCHEME_MATCH, "source_identity_mismatch")
    # ---- grounding: every bullet maps to evidence of one of the two sources
    sources_with_topic_bullet: set[str] = set()
    if len(d.claims) != len(d.bullets) or sorted(c.bullet_index for c in d.claims) != list(
            range(len(d.bullets))):
        fs.add(C.GROUNDING, "bullet_without_evidence")
    for claim in d.claims:
        if claim.bullet_index >= len(d.bullets):
            continue
        bullet = d.bullets[claim.bullet_index]
        chunk = knowledge.chunk(claim.chunk_id)
        if chunk is None or chunk.source_id != claim.source_id or claim.source_id not in allowed_ids:
            fs.add(C.GROUNDING, "claim_evidence_not_cited_source")
            continue
        if chunk.source_revision != claim.source_revision:
            fs.add(C.GROUNDING, "claim_revision_mismatch")
        core = _norm(bullet)
        text = _norm(chunk.text)
        if core not in text:
            words = set(lex_tokens(bullet))
            cover = len(words & set(lex_tokens(chunk.text))) / len(words) if words else 0
            fs.add(C.GROUNDING, "unsupported_claim" if cover < 0.85 else "claim_not_verbatim")
        if not _fact_pairs(bullet) <= _fact_pairs(chunk.text):
            fs.add(C.NUMBERS_SUPPORTED, "unsupported_number")
        if not numbers_have_units(bullet):
            fs.add(C.NUMBERS_SUPPORTED, "missing_unit")
        # conditions: the evidence sentence's qualifiers must survive in the bullet
        # (the evidence line is the one sharing the most content words with the bullet, so a
        # paraphrase that drops "before the cut-off time" is still compared with its source)
        bullet_terms = set(lex_tokens(bullet))
        scored_lines = [(len(bullet_terms & set(lex_tokens(ln))), ln)
                        for ln in re.split(r"\n|(?<=[.!?])\s+", chunk.text) if ln.strip()]
        best = max(scored_lines, default=(0, ""))
        line = best[1] if bullet_terms and best[0] >= len(bullet_terms) / 2 else None
        if line is not None:
            missing = {m.lower() for m in CONDITION_RE.findall(line)} - {
                m.lower() for m in CONDITION_RE.findall(bullet)}
            if missing:
                fs.add(C.CONDITIONS, "omitted_condition")
        if topic_matches(bullet, d.factual_topic):
            sources_with_topic_bullet.add(claim.source_id)
        else:
            fs.add(C.TOPIC_MATCH, "off_topic_bullet")
    if allowed_ids - sources_with_topic_bullet:
        fs.add(C.TOPIC_MATCH, "irrelevant_source")
    # ---- responsiveness to the confusion established from reviews
    if confusion.factual_topic != d.factual_topic or confusion.confusion_id != d.confusion_id:
        fs.add(C.RESPONSIVENESS, "explainer_topic_mismatch")
    facet = EXPLAINER_FACETS.get(confusion.category)
    if facet is not None and not any(facet.search(b) for b in d.bullets):
        fs.add(C.RESPONSIVENESS, "non_responsive_facet")
    # ---- compliance language, links, privacy, approval state
    for b in d.bullets:
        _language(fs, b)
        for code in bullet_language_codes(b):
            fs.add(C.ADVICE, code)
        if any(u not in urls for u in find_urls(b)):
            fs.add(C.URL_ALLOWLIST, "invented_or_unregistered_link")
    if default_service.scan_structure({"title": d.title, "summary": d.summary,
                                       "bullets": d.bullets}).has_findings:
        fs.add(C.PRIVACY, "privacy_sensitive_output")
    if d.approved or d.status != "in_review":
        fs.add(C.ROUTE_CONSISTENCY, "auto_approval_forbidden")
    return _collect(fs, "explainer")
