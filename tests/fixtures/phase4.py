"""SYNTHETIC Phase 4 fixtures: the investor loop over the synthetic .test corpus (offline).

Questions here are synthetic. Fake-provider results are deterministic test doubles — never
live-model evaluation.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fixtures.phase3_corpus import SyntheticCorpus, build_synthetic_corpus

from groww_capstone.investor.graph import InvestorContext, run_investor_graph
from groww_capstone.investor.service import InvestorQueueService
from groww_capstone.llm.client import StructuredLlmClient
from groww_capstone.models.common import new_id
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.rag.graph import RagContext
from groww_capstone.storage.repositories import Storage

#: Synthetic corpus sources were fetched "now"; keep the clock near it so they are fresh.
T0 = datetime.now(UTC)


class Clock:
    def __init__(self, start: datetime = T0) -> None:
        self.t = start

    def __call__(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t = self.t + timedelta(seconds=seconds)


def rag_context(corpus: SyntheticCorpus, **kw: Any) -> RagContext:
    return RagContext(registry=corpus.registry, index=corpus.index, retriever=corpus.retriever,
                      min_score=0.0, max_retries=kw.pop("max_retries", 2), **kw)


def investor_context(corpus: SyntheticCorpus, **kw: Any) -> InvestorContext:
    llm = kw.pop("llm", None)
    rag_kw = {k: kw.pop(k) for k in list(kw) if k in ("max_retries", "retriever", "index")}
    rag = rag_context(corpus, **{k: v for k, v in rag_kw.items() if k == "max_retries"})
    if "retriever" in rag_kw:
        rag.retriever = rag_kw["retriever"]
    if "index" in rag_kw:
        rag.index = rag_kw["index"]
    return InvestorContext(rag=rag, llm=llm, **kw)


def ask(ctx: InvestorContext, question: str):  # type: ignore[no-untyped-def]
    return run_investor_graph(new_id("qst"), guard_investor_question(question), ctx)


@dataclass
class QueueSetup:
    corpus: SyntheticCorpus
    storage: Storage
    service: InvestorQueueService
    clock: Clock


def make_service(corpus: SyntheticCorpus, storage: Storage, *, clock: Clock | None = None,
                 worker_id: str = "wrk_workeralpha", context_factory=None,  # type: ignore[no-untyped-def]
                 llm_factory=None, **kw: Any) -> InvestorQueueService:  # type: ignore[no-untyped-def]
    clock = clock or Clock()
    return InvestorQueueService(
        storage.investor_queue,
        context_factory=context_factory or (lambda: investor_context(corpus)),
        llm_factory=llm_factory or (lambda: None), worker_id=worker_id, now=clock, **kw)


def setup_queue(tmp_path: Path, storage: Storage) -> QueueSetup:
    corpus = build_synthetic_corpus(tmp_path, storage)
    clock = Clock()
    return QueueSetup(corpus, storage, make_service(corpus, storage, clock=clock), clock)


# ------------------------------------------------------------------ fake LLM helpers
_CHUNK = re.compile(r"\[(chk_[a-z]+)\] ([^\n]*)")


def draft_from(substring: str):  # type: ignore[no-untyped-def]
    """A scripted 'LLM draft' that copies the evidence line containing ``substring``."""
    def respond(system: str, messages: list[dict[str, str]]) -> str:
        text = messages[0]["content"]
        for cid, line in _CHUNK.findall(text):
            if substring in line:
                sentence = next(s for s in re.split(r"(?<=[.!?])\s+", line) if substring in s)
                return json.dumps({"sentences": [{"text": sentence.strip(), "chunk_id": cid}]})
        return json.dumps({"sentences": []})
    return respond


PLAN_OK = json.dumps({"search_queries": ["minimum SIP amount"], "candidate_source_ids": []})
AGREE = json.dumps({"opinion": "agree", "concerns": []})


def llm_client(provider: Any, max_requests: int = 10) -> StructuredLlmClient:
    return StructuredLlmClient(provider, max_requests=max_requests, max_repair_retries=0)
