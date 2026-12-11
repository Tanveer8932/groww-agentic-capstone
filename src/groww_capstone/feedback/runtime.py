"""Wiring the weekly loop to the real runtime (settings, index, registry) — Phase 5.

Offline by default: no LLM client is created unless ``WEEKLY_USE_LLM=true`` **and** a Groq key is
configured. Nothing here makes a network request.
"""

from __future__ import annotations

from collections.abc import Callable

from groww_capstone.config import Settings
from groww_capstone.feedback.explainer import ExplainerKnowledge
from groww_capstone.feedback.question_frequency import QuestionFrequencyService
from groww_capstone.feedback.service import WeeklyFeedbackService, weekly_llm_from_settings
from groww_capstone.investor.runtime import KnowledgeRuntime, load_knowledge
from groww_capstone.knowledge.embeddings import Embedder
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import utc_now


def explainer_knowledge(settings: Settings, knowledge: KnowledgeRuntime) -> ExplainerKnowledge:
    return ExplainerKnowledge(registry=knowledge.registry, index=knowledge.index,
                              retriever=knowledge.retriever,
                              freshness_days=settings.source_freshness_days, now=utc_now)


def scheme_alias_lookup(knowledge: KnowledgeRuntime) -> Callable[[str], list[str]]:
    def aliases(scheme_id: str) -> list[str]:
        sch = knowledge.registry.scheme(scheme_id)
        return [sch.display_name, *sch.aliases] if sch else []
    return aliases


def build_question_service(storage: Storage, embedder_factory: Callable[[], Embedder],
                           knowledge: KnowledgeRuntime) -> QuestionFrequencyService:
    """Phase 6: semantic question-frequency analysis with the existing FastEmbed BGE embedder."""
    return QuestionFrequencyService(storage, embedder_factory,
                                    scheme_aliases=scheme_alias_lookup(knowledge))


def build_weekly_service(settings: Settings, storage: Storage,
                         embedder_factory: Callable[[], Embedder],
                         knowledge: KnowledgeRuntime | None = None) -> WeeklyFeedbackService:
    knowledge = knowledge or load_knowledge(settings, embedder_factory)
    return WeeklyFeedbackService(
        storage, explainer_knowledge(settings, knowledge),
        min_reviews=settings.min_reviews_for_pulse,
        live_max_age_days=settings.live_data_max_age_days,
        llm_factory=lambda: weekly_llm_from_settings(settings),
        questions=build_question_service(storage, embedder_factory, knowledge))
