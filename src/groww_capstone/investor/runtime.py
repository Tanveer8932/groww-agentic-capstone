"""Wiring the investor loop to the real runtime (index, registry, settings) — Phase 4.

Offline by default: the LLM factory returns ``None`` unless ``RAG_USE_LLM=true`` **and** a Groq key
is configured (see ``llm.client_from_settings``). No credential is ever required to run.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from groww_capstone.config import Settings
from groww_capstone.errors import AppError
from groww_capstone.investor.graph import InvestorContext
from groww_capstone.investor.service import InvestorQueueService
from groww_capstone.knowledge.embeddings import Embedder
from groww_capstone.knowledge.index import LoadedIndex, load_index
from groww_capstone.knowledge.retrieval import HybridRetriever
from groww_capstone.knowledge.source_registry import (
    SourceRegistry,
    default_registry_path,
    load_registry,
)
from groww_capstone.llm import client_from_settings
from groww_capstone.llm.client import StructuredLlmClient
from groww_capstone.rag.canonical import SqliteCanonicalExplainerLookup
from groww_capstone.rag.canonical_reuse import SqliteCanonicalReuse
from groww_capstone.rag.graph import RagContext
from groww_capstone.storage.repositories import Storage


@dataclass
class KnowledgeRuntime:
    registry: SourceRegistry
    index: LoadedIndex | None
    retriever: HybridRetriever | None
    index_error: str | None = None


def load_knowledge(settings: Settings, embedder_factory: Callable[[], Embedder]
                   ) -> KnowledgeRuntime:
    registry = load_registry(default_registry_path())
    try:
        index = load_index(settings.index_dir, registry=registry)
    except AppError as exc:  # missing or failed integrity: the orchestrator falls back
        return KnowledgeRuntime(registry, None, None, exc.public_message)
    retriever = HybridRetriever(index, embedder_factory(), fusion=settings.retrieval_fusion,
                                dense_weight=settings.retrieval_dense_weight)
    return KnowledgeRuntime(registry, index, retriever)


def make_context_factory(settings: Settings, knowledge: KnowledgeRuntime, storage: Storage
                         ) -> Callable[[], InvestorContext]:
    def factory() -> InvestorContext:
        rag = RagContext(registry=knowledge.registry, index=knowledge.index,
                         retriever=knowledge.retriever, min_score=settings.retrieval_min_score,
                         top_k=settings.retrieval_top_k,
                         max_retries=settings.max_retrieval_retries,
                         freshness_days=settings.source_freshness_days,
                         canonical=SqliteCanonicalExplainerLookup(storage.db),
                         # Phase 6: validated reuse; isolated test approval fixtures are refused
                         canonical_reuse=SqliteCanonicalReuse(storage.db,
                                                              allow_fixture_approvals=False))
        return InvestorContext(rag=rag)
    return factory


def make_llm_factory(settings: Settings) -> Callable[[], StructuredLlmClient | None]:
    return lambda: client_from_settings(settings)


def build_service(settings: Settings, storage: Storage, knowledge: KnowledgeRuntime, *,
                  worker_id: str | None = None) -> InvestorQueueService:
    return InvestorQueueService(storage.investor_queue,
                                context_factory=make_context_factory(settings, knowledge, storage),
                                llm_factory=make_llm_factory(settings), worker_id=worker_id)


def reuse_environment(settings: Settings, knowledge: KnowledgeRuntime):  # type: ignore[no-untyped-def]
    """Phase 6: the read-only environment the canonical reuse validator checks against."""
    from groww_capstone.rag.canonical_reuse import ReuseEnvironment
    from groww_capstone.timeutils import utc_now

    index = knowledge.index
    meta = {s["source_id"]: s for s in index.manifest["sources"]} if index is not None else {}
    return ReuseEnvironment(registry=knowledge.registry, source_meta=meta,
                            chunk=(lambda cid: index.by_id(cid)) if index is not None
                            else (lambda cid: None),
                            now=utc_now(), freshness_days=settings.source_freshness_days)
