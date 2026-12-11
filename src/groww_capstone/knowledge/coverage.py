"""Source status and factual-topic coverage reports (metadata only, no source text).

Coverage levels per (scheme, topic):

* ``scheme_specific`` — a verified source *of that scheme* has a chunk on the topic.
* ``general_education_only`` — only general AMFI/SEBI education covers the topic; it can explain the
  concept but can never supply a scheme's value (expense ratio, exit load, lock-in…).
* ``unsupported`` — no verified evidence at all.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from groww_capstone.knowledge.facts import (
    TOPIC_PATTERNS,
    extract_field_fact,
    extract_numeric_facts,
)
from groww_capstone.knowledge.index import LoadedIndex
from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.models.enums import FactTopic, VerificationStatus
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import isoformat_utc, utc_now

#: Topics in the capstone's factual scope, in report order.
SCOPE_TOPICS: tuple[FactTopic, ...] = (
    FactTopic.SCHEME_CATEGORY, FactTopic.PLAN_IDENTITY, FactTopic.EXPENSE_RATIO,
    FactTopic.EXIT_LOAD, FactTopic.LOCK_IN, FactTopic.MINIMUM_INVESTMENT, FactTopic.KYC,
    FactTopic.REDEMPTION, FactTopic.NAV, FactTopic.FEE_DEFINITION, FactTopic.SCHEME_RESTRICTION,
)
#: Topics whose answer is a scheme-specific value; general education can only define them.
SCHEME_VALUE_TOPICS = frozenset({
    FactTopic.SCHEME_CATEGORY, FactTopic.EXPENSE_RATIO, FactTopic.EXIT_LOAD, FactTopic.LOCK_IN,
    FactTopic.MINIMUM_INVESTMENT, FactTopic.SCHEME_RESTRICTION,
})


def effective_verification(status: VerificationStatus, last_checked: datetime | None,
                           freshness_days: int, now: datetime | None = None) -> VerificationStatus:
    """Read-time freshness: a verified source not re-checked within the window is stale."""
    if status is VerificationStatus.VERIFIED and last_checked is not None:
        if (now or utc_now()) - last_checked > timedelta(days=freshness_days):
            return VerificationStatus.STALE
    return status


def source_status(registry: SourceRegistry, storage: Storage, *, freshness_days: int,
                  now: datetime | None = None) -> list[dict[str, Any]]:
    rows = []
    for src in registry.sources:
        rec = storage.sources.get(src.source_id)
        rev = storage.sources.latest_revision(src.source_id)
        attempts = storage.sources.fetch_attempts(src.source_id, limit=1)
        status = rec.verification_status if rec else VerificationStatus.UNVERIFIED
        rows.append({
            "source_id": src.source_id,
            "title": src.title,
            "publisher": src.publisher,
            "official_url": src.official_url,
            "category": src.category.value,
            "corpus_origin": src.corpus_origin.value,
            "scheme_id": src.scheme_id,
            "plan_type": src.plan_type.value,
            "verification_status": effective_verification(
                status, rev.last_checked_at if rev else None, freshness_days, now).value,
            "fetch_status": rec.fetch_status.value if rec else "not_fetched",
            "last_attempt_http_status": attempts[0].http_status if attempts else None,
            "last_attempt_at": isoformat_utc(attempts[0].attempted_at) if attempts else None,
            "last_checked_at": isoformat_utc(rev.last_checked_at) if rev else None,
            "effective_date": rev.effective_date.isoformat() if rev and rev.effective_date else None,
            "revision": rev.revision if rev else None,
            "content_sha256": rev.content_sha256 if rev else None,
            "extraction_status": rev.extraction_status if rev else None,
            "block_count": rev.block_count if rev else None,
            "fact_count": rev.fact_count if rev else None,
            "flags": list(rev.flags) if rev else [],
        })
    return rows


def _value_level(chunks: list[Any], topic: FactTopic) -> str | None:
    """For a value topic: is a usable value (with unit, not illustrative) actually stated?"""
    rx = TOPIC_PATTERNS.get(topic)
    if rx is None:
        return None
    facts = []
    for c in chunks:
        for line in c.text.split("\n"):
            field_fact = extract_field_fact(line, offset=0, section=c.section,
                                            scheme_id=c.scheme_id, plan_type=c.plan_type)
            found = [field_fact] if field_fact else extract_numeric_facts(
                line, offset=0, section=c.section, scheme_id=c.scheme_id, plan_type=c.plan_type)
            facts += [f for f in found if rx.search(f.excerpt + " " + f.section)]
    if any(f.unit != "unstated" and not f.illustrative for f in facts):
        return "value_stated"
    if any(f.unit == "unstated" for f in facts):
        return "value_unit_not_stated"
    return "mentioned_without_value"


def coverage_report(registry: SourceRegistry, index: LoadedIndex | None) -> dict[str, Any]:
    """Per scheme and topic. Value topics report whether a value is actually stated
    (``value_stated`` / ``value_unit_not_stated`` / ``mentioned_without_value``); other topics
    report ``scheme_specific`` text, ``general_education_only``, or ``unsupported``."""
    chunks = index.chunks if index else []
    general_topics = {t for c in chunks if c.scheme_id is None for t in c.topics}
    general_sources: dict[str, set[str]] = {}
    for c in chunks:
        if c.scheme_id is None:
            for t in c.topics:
                general_sources.setdefault(t, set()).add(c.source_id)
    schemes = []
    for scheme in registry.schemes:
        own = [c for c in chunks if c.scheme_id == scheme.scheme_id]
        own_topics = {t for c in own for t in c.topics}
        topics = {}
        for topic in SCOPE_TOPICS:
            topical = [c for c in own if topic.value in c.topics]
            if topical and topic in SCHEME_VALUE_TOPICS | {FactTopic.NAV} and topic is not (
                FactTopic.SCHEME_CATEGORY
            ):
                level = _value_level(topical, topic) or "scheme_specific"
            elif topic.value in own_topics:
                level = "scheme_specific"
            elif topic.value in general_topics:
                level = "general_education_only"
            else:
                level = "unsupported"
            topics[topic.value] = level
        schemes.append({
            "scheme_id": scheme.scheme_id,
            "display_name": scheme.display_name,
            "indexed_sources": sorted({c.source_id for c in own}),
            "registered_sources": [s.source_id for s in registry.sources_for_scheme(scheme.scheme_id)],
            "topics": topics,
        })
    return {
        "generated_at": isoformat_utc(utc_now()),
        "index_built_at": index.manifest["built_at"] if index else None,
        "schemes": schemes,
        "general_topics": {t.value: sorted(general_sources.get(t.value, set()))
                           for t in SCOPE_TOPICS},
        "scheme_value_topics": sorted(t.value for t in SCHEME_VALUE_TOPICS),
    }
