"""Weekly run lifecycle (Phase 5): identity, idempotency, restart recovery, safe failure.

One call — :meth:`WeeklyFeedbackService.run` — executes every stage up to the human approval gate,
so an external scheduler (Phase 9) can invoke it without manual steps.

* **Run identity**: SHA-256 of pipeline version, mode, ISO week, dataset revision (hash of the
  window's review IDs and text hashes), analysis revision and — Phase 6 — the eligible
  investor-question dataset revision (fingerprint of the week's occurrence set), the question
  grouping version and the synthetic-demonstration flag. New legitimate question occurrences
  therefore produce a *new* analysis revision (``rerun_of`` the previous run) instead of being
  hidden by the cached run; identical review and question datasets return the stored run. The same data and week map to the
  same run: a finished run is returned as-is (no re-execution, no overwrite).
* **Rerun**: ``rerun=True`` creates a *new* run with ``analysis_revision + 1`` and ``rerun_of`` set;
  earlier runs and their artefacts are never modified (terminal runs are immutable in the DB).
* **Duplicate execution**: a run that is ``running`` and not stale is refused.
* **Restart recovery**: a ``running`` run older than ``stale_after`` (worker died) is reclaimed and
  executed again under the same run ID; nothing partial exists because all artefacts are written
  in one transaction at the end.
* **Safe failure**: any error marks the run ``failed`` with a safe code; exception text is never
  stored or logged.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from groww_capstone.config import Settings
from groww_capstone.errors import AppError, PrivacyViolationError, StorageError, WindowError
from groww_capstone.feedback.explainer import ExplainerKnowledge
from groww_capstone.feedback.graph import (
    WeeklyContext,
    WeeklyWorkflowError,
    run_weekly_graph,
)
from groww_capstone.feedback.question_frequency import GROUPING_VERSION, QuestionFrequencyService
from groww_capstone.feedback.selection import load_reviews, select_period
from groww_capstone.llm import client_from_settings
from groww_capstone.llm.base import LlmProvider
from groww_capstone.llm.client import StructuredLlmClient
from groww_capstone.logging import log_event
from groww_capstone.models.common import new_id
from groww_capstone.models.enums import DatasetKind
from groww_capstone.storage.repositories import Storage
from groww_capstone.storage.weekly import NewWeeklyRun
from groww_capstone.timeutils import utc_now

_log = logging.getLogger(__name__)
PIPELINE_VERSION = "weekly-1"
TERMINAL = frozenset({"awaiting_approval", "insufficient_data", "blocked", "failed", "completed"})


@dataclass(frozen=True)
class WeeklyRunRequest:
    mode: DatasetKind
    iso_week: str | None = None  # None: previous complete IST week (live mode only)
    rerun: bool = False
    trigger_source: str = "cli"
    min_reviews: int | None = None
    #: Phase 6 demonstration/evaluation mode: synthetic question fixtures participate (labelled).
    include_synthetic_questions: bool = False


@dataclass(frozen=True)
class WeeklyRunOutcome:
    run_id: str
    status: str
    reused: bool
    iso_week: str
    input_review_count: int
    eligible_review_count: int | None
    pulse_outcome: str | None
    explainer_outcome: str | None
    llm_requests: int
    error_code: str | None = None


def run_key(mode: DatasetKind, iso_week: str, dataset_revision: str, analysis_revision: int,
            question_revision: str | None = None, grouping_version: str | None = None,
            include_synthetic: bool = False) -> str:
    raw = f"{PIPELINE_VERSION}|{mode.value}|{iso_week}|{dataset_revision}|{analysis_revision}"
    if question_revision is not None:
        raw += f"|q:{question_revision}|{grouping_version}|syn:{int(include_synthetic)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def weekly_llm_from_settings(settings: Settings, provider: LlmProvider | None = None
                             ) -> StructuredLlmClient | None:
    """A shared, budgeted client when weekly LLM use is enabled **and** credentials exist;
    otherwise ``None`` (deterministic). Never makes a request by itself."""
    if provider is None and (not settings.weekly_use_llm or settings.groq_api_key is None):
        return None
    return client_from_settings(settings.model_copy(update={"rag_use_llm": True}), provider)


class WeeklyFeedbackService:
    def __init__(self, storage: Storage, knowledge: ExplainerKnowledge, *, min_reviews: int,
                 live_max_age_days: int,
                 llm_factory: Callable[[], StructuredLlmClient | None] = lambda: None,
                 now: Callable[[], datetime] = utc_now,
                 stale_after: timedelta = timedelta(minutes=30),
                 questions: QuestionFrequencyService | None = None) -> None:
        self.storage = storage
        self.knowledge = knowledge
        self.min_reviews = min_reviews
        self.live_max_age_days = live_max_age_days
        self.llm_factory = llm_factory
        self.now = now
        self.stale_after = stale_after
        self.questions = questions  # Phase 6 direction A (None: no question analysis)

    def _outcome(self, run_id: str, reused: bool) -> WeeklyRunOutcome:
        row = self.storage.weekly.get(run_id)
        assert row is not None
        return WeeklyRunOutcome(
            run_id=run_id, status=row["status"], reused=reused, iso_week=row["iso_week"],
            input_review_count=row["review_count"],
            eligible_review_count=row["eligible_review_count"],
            pulse_outcome=row["pulse_outcome"], explainer_outcome=row["explainer_outcome"],
            llm_requests=row["llm_requests"], error_code=row["error_code"])

    def run(self, req: WeeklyRunRequest) -> WeeklyRunOutcome:
        now = self.now()
        period = select_period(req.mode, iso_week=req.iso_week, storage=self.storage,
                               live_max_age_days=self.live_max_age_days, now=now)
        selection = load_reviews(period, self.storage)
        week = period.window.iso_week
        minimum = req.min_reviews or self.min_reviews
        incl = req.include_synthetic_questions
        qrev = self.questions.revision(week, incl) if self.questions is not None else None
        gver = GROUPING_VERSION if self.questions is not None else None
        latest = self.storage.weekly.latest_matching(req.mode.value, week,
                                                     selection.dataset_revision, qrev, gver, incl)
        newest = self.storage.weekly.latest_for(req.mode.value, week, selection.dataset_revision)
        run_id: str
        if latest is not None and not req.rerun:
            if latest["status"] in TERMINAL:
                return self._outcome(latest["run_id"], reused=True)
            if latest["status"] == "running":
                if not self.storage.weekly.reclaim_stale(latest["run_id"], now - self.stale_after):
                    raise StorageError("This weekly run is already executing.")
            run_id = latest["run_id"]
        else:
            if latest is not None and latest["status"] not in TERMINAL:
                raise StorageError("This weekly run is already executing.")
            # a changed question dataset (or a rerun) is a new analysis revision of this week
            prev = newest
            revision = (prev["analysis_revision"] + 1) if prev is not None else 1
            run_id = new_id("wrun")
            self.storage.weekly.create(NewWeeklyRun(
                run_id=run_id, run_key=run_key(req.mode, week, selection.dataset_revision, revision,
                                               qrev, gver, incl),
                mode=req.mode.value, iso_week=week, window_start=period.window.start,
                window_end=period.window.end, as_of_date=period.window.as_of,
                period_label=period.label, review_count=selection.input_count,
                dataset_revision=selection.dataset_revision, analysis_revision=revision,
                min_reviews=minimum, trigger_source=req.trigger_source,
                rerun_of=prev["run_id"] if prev is not None else None,
                question_dataset_revision=qrev, question_grouping_version=gver,
                include_synthetic_questions=incl))
        self.storage.weekly.start(run_id, now)
        log_event(_log, "weekly.run_started", run_id=run_id, iso_week=week,
                  dataset_kind=req.mode.value)
        llm = self.llm_factory()
        ctx = WeeklyContext(
            storage=self.storage, knowledge=self.knowledge, run_id=run_id, mode=req.mode,
            iso_week=week, expected_dataset_revision=selection.dataset_revision,
            min_reviews=minimum, live_max_age_days=self.live_max_age_days, llm=llm, now=self.now,
            questions=self.questions, include_synthetic_questions=incl,
            expected_question_revision=qrev)
        try:
            run_weekly_graph(ctx)
        except Exception as exc:  # noqa: BLE001 - every failure becomes a safe terminal state
            code = _error_code(exc)
            self.storage.weekly.fail(run_id, code, [{"stage": "failed", "decision": code}],
                                     llm.usage.requests if llm is not None else 0)
            log_event(_log, "weekly.run_failed", run_id=run_id, error_code=code)
            return self._outcome(run_id, reused=False)
        self._verify_persisted_counts(run_id)
        out = self._outcome(run_id, reused=False)
        log_event(_log, "weekly.run_finished", run_id=run_id, status=out.status)
        return out

    def _verify_persisted_counts(self, run_id: str) -> None:
        """Post-persistence check: stored theme counts equal the persisted assignments."""
        for stored, counted in self.storage.weekly.persisted_theme_counts(run_id).values():
            if stored != counted:
                raise StorageError("Persisted theme counts do not match assignments.")


def _error_code(exc: BaseException) -> str:
    if isinstance(exc, PrivacyViolationError):
        return "privacy_violation"
    if isinstance(exc, WindowError):
        return "invalid_window"
    if isinstance(exc, StorageError):
        return "storage_error"
    if isinstance(exc, WeeklyWorkflowError):
        return exc.reason_code
    if isinstance(exc, AppError):
        return "validation_failed"
    if type(exc).__name__ == "GraphRecursionError":
        return "graph_recursion_limit"
    return "unexpected_error"
