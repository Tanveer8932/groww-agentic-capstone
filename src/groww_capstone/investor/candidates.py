"""Code-owned candidates: refusals, clarifications, and explicit fallbacks (Phase 4).

No model writes these. Messages are the constants in :mod:`groww_capstone.rag.messages`; an
educational link is attached only from a registered source that is verified in the current index;
a fallback names exactly the documents that were searched (or says that none was).
"""

from __future__ import annotations

from typing import Any

from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.models.enums import FactTopic, QuestionIntent
from groww_capstone.rag.messages import (
    CLARIFICATIONS,
    EDUCATIONAL_LINKS,
    REFUSALS,
    fallback_message,
)
from groww_capstone.rag.models import (
    ClarificationResult,
    EvidenceRef,
    InsufficientEvidenceResult,
    RefusalResult,
)
from groww_capstone.rag.scope import ScopeCategory

PLAN_OPTIONS = ["Direct Plan", "Regular Plan"]


def educational_link(registry: SourceRegistry, source_meta: dict[str, dict[str, Any]],
                     topic: FactTopic) -> EvidenceRef | None:
    """First verified educational source registered for ``topic`` (never invented)."""
    for sid in EDUCATIONAL_LINKS.get(topic, ()):
        meta = source_meta.get(sid)
        src = registry.get(sid)
        if meta and src and meta.get("verification_status") == "verified":
            return EvidenceRef(source_id=sid, source_revision=meta["revision"],
                               official_url=src.official_url, title=src.title)
    return None


def refusal_candidate(category: ScopeCategory, intent: QuestionIntent, reason_code: str,
                      topic: FactTopic, registry: SourceRegistry,
                      source_meta: dict[str, dict[str, Any]]) -> RefusalResult:
    if intent is QuestionIntent.FACTUAL:  # a refusal is never for a factual intent
        intent = QuestionIntent.OUT_OF_SCOPE
    return RefusalResult(
        category=category.value, intent=intent, message=REFUSALS[category],
        educational_link=educational_link(registry, source_meta, topic),
        routing_note=f"refused:{reason_code}",
    )


def clarification_candidate(reason_code: str, scheme_ids: list[str],
                            registry: SourceRegistry) -> ClarificationResult:
    if reason_code == "multiple_schemes":
        options = [s.display_name for sid in scheme_ids if (s := registry.scheme(sid))]
    elif "plan" in reason_code:
        options = list(PLAN_OPTIONS)
    else:
        options = [s.display_name for s in registry.schemes]
    return ClarificationResult(reason_code=reason_code, message=CLARIFICATIONS[reason_code],
                               options=options, routing_note=f"clarification:{reason_code}")


def fallback_candidate(reason_code: str, searched_source_ids: list[str], topic: FactTopic,
                       retrieval_attempts: int, registry: SourceRegistry,
                       source_meta: dict[str, dict[str, Any]]) -> InsufficientEvidenceResult:
    titles = [src.title for sid in searched_source_ids if (src := registry.get(sid))]
    link = educational_link(registry, source_meta, topic)
    return InsufficientEvidenceResult(
        reason_code=reason_code, message=fallback_message(reason_code, titles, link is not None),
        documents_attempted=titles, retrieval_attempts=min(retrieval_attempts, 4),
        educational_link=link, routing_note=f"insufficient_evidence:{reason_code}",
    )
