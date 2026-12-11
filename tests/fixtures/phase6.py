"""SYNTHETIC Phase 6 fixtures: both loops over the synthetic Phase 5 corpus, in isolated temporary
databases. Investor questions here are synthetic fixtures (never investor activity), and approval
records created here are **isolated test fixtures** (approver prefixed ``isolated-fixture:``) —
never production human approvals.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from fixtures.phase5 import REVIEWS, WEEK, build_corpus, import_rows

from groww_capstone.approvals.binding import content_sha256
from groww_capstone.feedback.question_frequency import QuestionFrequencyService
from groww_capstone.feedback.service import WeeklyFeedbackService, WeeklyRunRequest
from groww_capstone.investor.graph import InvestorContext
from groww_capstone.investor.service import InvestorQueueService
from groww_capstone.models.common import new_id
from groww_capstone.models.enums import DatasetKind, QuestionOrigin
from groww_capstone.rag.canonical_reuse import FIXTURE_APPROVER_PREFIX, SqliteCanonicalReuse
from groww_capstone.rag.graph import RagContext
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import isoformat_utc

#: Inside 2026-W10 (IST), the week of the synthetic Phase 5 reviews.
Q_TIME = datetime(2026, 3, 4, 6, 0, tzinfo=UTC)
NEXT_WEEK_TIME = datetime(2026, 3, 10, 6, 0, tzinfo=UTC)  # 2026-W11
WEEKLY_NOW = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
FIXTURE_APPROVER = FIXTURE_APPROVER_PREFIX + "phase6-test"

KYC_DOCS_PARAPHRASES = [
    "What documents are required for KYC?",
    "Which documents do I need to submit for KYC?",
    "What proofs are needed to complete mutual fund KYC?",
    "What documents are needed to complete KYC?",
    "Which documents are required to complete my KYC?",
    "What documents are required for KYC?",
]


class ConstantEmbedder:
    """Test double: every text gets the same vector (similarity 1.0). Grouping then depends only on
    the exact partition and qualifier rules — used where counting, not semantics, is under test.
    Never reported as semantic quality."""

    name = "test:constant"

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        return np.ones((len(texts), 4), dtype=np.float32) / 2.0


class TableEmbedder:
    """Test double with explicit vectors per normalised text (unknown texts are orthogonal)."""

    name = "test:table"

    def __init__(self, table: dict[str, list[float]]) -> None:
        self.table = table

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        rows = []
        for i, t in enumerate(texts):
            v = np.array(self.table.get(t, [0.0] * 3 + [float(i + 1)]), dtype=np.float64)
            rows.append(v / np.linalg.norm(v))
        return np.vstack(rows).astype(np.float32) if rows else np.zeros((0, 4), np.float32)


class Clock:
    def __init__(self, t: datetime = Q_TIME) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t

    def tick(self, seconds: float = 60) -> None:
        self.t += timedelta(seconds=seconds)


class RetrieverSpy:
    """Counts fresh hybrid retrieval calls (proof of retrieval avoidance)."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls = 0

    def retrieve(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        return self.inner.retrieve(*args, **kwargs)


@dataclass
class Loops:
    storage: Storage
    corpus: Any
    clock: Clock
    spy: RetrieverSpy
    investor: InvestorQueueService
    weekly: WeeklyFeedbackService
    questions: QuestionFrequencyService
    reuse: SqliteCanonicalReuse
    asked: list[str] = field(default_factory=list)

    def ask(self, text: str, *, key: str | None = None,
            origin: QuestionOrigin = QuestionOrigin.SYNTHETIC_FIXTURE) -> str | None:
        self.clock.tick()
        res = self.investor.submit(text, origin, idempotency_key=key)
        if not res.accepted:
            return None
        assert res.question_id is not None
        self.investor.process_question(res.question_id)
        self.asked.append(res.question_id)
        return res.question_id

    def run_week(self, *, demo: bool = True, week: str = WEEK, rerun: bool = False):  # type: ignore[no-untyped-def]
        return self.weekly.run(WeeklyRunRequest(DatasetKind.HISTORICAL, week, rerun=rerun,
                                                trigger_source="test",
                                                include_synthetic_questions=demo))


def build_loops(tmp_path: Path, storage: Storage, *, embedder: Any = None,
                allow_fixture_approvals: bool = True, import_reviews: bool = True) -> Loops:
    corpus = build_corpus(tmp_path, storage)
    if import_reviews:
        import_rows(storage, tmp_path, REVIEWS)
    clock = Clock()
    spy = RetrieverSpy(corpus.retriever)
    reuse = SqliteCanonicalReuse(storage.db, allow_fixture_approvals=allow_fixture_approvals)

    def ctx() -> InvestorContext:
        rag = RagContext(registry=corpus.registry, index=corpus.index, retriever=spy,  # type: ignore[arg-type]
                         min_score=0.0, max_retries=2, canonical_reuse=reuse)
        return InvestorContext(rag=rag)

    investor = InvestorQueueService(storage.investor_queue, context_factory=ctx, now=clock,
                                    worker_id="wrk_phasesixtest")

    def aliases(sid: str) -> list[str]:
        s = corpus.registry.scheme(sid)
        return [s.display_name, *s.aliases] if s else []

    qsvc = QuestionFrequencyService(storage, lambda: embedder or ConstantEmbedder(),
                                    scheme_aliases=aliases)
    weekly = WeeklyFeedbackService(storage, corpus.knowledge, min_reviews=5, live_max_age_days=14,
                                   now=lambda: WEEKLY_NOW, questions=qsvc)
    return Loops(storage, corpus, clock, spy, investor, weekly, qsvc, reuse)


# ------------------------------------------------------------------ isolated approval fixture
def approve_fixture(storage: Storage, explainer_id: str, revision: int = 1, *,
                    approver: str = FIXTURE_APPROVER, content_hash: str | None = None) -> str:
    """ISOLATED TEST FIXTURE: an approved content approval bound to the exact explainer revision
    and content hash, then the explainer marked approved. Never used on a production database."""
    row = storage.weekly.explainer(explainer_id, revision)
    assert row is not None
    now = isoformat_utc(datetime.now(UTC))
    approval_id = new_id("apr")
    with storage.db.transaction() as conn:
        conn.execute(
            "INSERT INTO approval_records (approval_id, approval_kind, action_type, target_type,"
            " target_id, content_revision, content_sha256, status, approver_id, decided_at,"
            " created_at) VALUES (?, 'content_approval', 'content_review', 'canonical_explainer',"
            " ?, ?, ?, 'approved', ?, ?, ?)",
            (approval_id, explainer_id, revision, content_hash or row["content_sha256"], approver,
             now, now))
        conn.execute("UPDATE canonical_explainers SET status = 'approved', approved_at = ?"
                     " WHERE explainer_id = ? AND revision = ?", (now, explainer_id, revision))
    return approval_id


def completed_explainers(storage: Storage) -> list[Any]:
    return storage.weekly.list_explainers()


def draft_view(storage: Storage, question_id: str) -> dict[str, Any]:
    v = storage.investor_queue.draft_for_question(question_id)
    assert v is not None
    return v


def reviews_of(storage: Storage, draft_id: str) -> list[dict[str, Any]]:
    return storage.investor_queue.reviews_for_draft(draft_id)


def structured_questions(storage: Storage, run_id: str) -> dict[str, Any]:
    p = storage.weekly.pulse(run_id)
    assert p is not None
    return json.loads(p["structured_json"])["recurring_investor_questions"]


def content_hash(text: str) -> str:
    return content_sha256(text)
