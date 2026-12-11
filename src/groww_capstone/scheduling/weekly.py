"""Weekly pulse scheduler (Phase 9): one idempotent *tick*, invoked by an external trigger.

Architecture (one mechanism, no in-process scheduler):

* An external trigger (a cron process next to the dashboard, sharing its SQLite volume) runs
  ``python -m groww_capstone.jobs.scheduler tick``. The trigger may fire exactly at the slot or
  more often; every tick is idempotent.
* A tick resolves the most recent schedule slot that is due (default Monday 09:00
  Asia/Kolkata), derives the **previous complete IST ISO week** from the slot date, and claims a
  ``scheduler_runs`` row keyed by ``weekly_pulse:<mode>:<iso_week>`` (UNIQUE). ``BEGIN IMMEDIATE``
  serializes concurrent claims; a second trigger for the same week is recorded and refused.
* A running claim holds a lease. A worker that died leaves an expired lease, which the next tick
  reclaims (restart recovery). Failed slots are retried by later ticks up to ``max_attempts``.
* Live mode only reads ``dataset_kind = 'live'`` reviews. Before analysis the tick validates
  freshness: no live data, a latest live import that predates the end of the target week, or a
  newest live review older than ``live_max_age_days`` each produce an explicit
  ``insufficient_data`` outcome with a reason code. Historical data is never substituted.
* Otherwise the existing :class:`~groww_capstone.feedback.service.WeeklyFeedbackService` runs the
  themes → pulse → recurring questions → canonical explainer workflow, which enforces the minimum
  review threshold and stops at the human approval gate.
* The tick never creates approvals, action authorizations or executions. It counts both before and
  after the run and fails the slot if either changed; ``external_actions_executed`` is pinned to 0.

Logs carry IDs, codes and counts only.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from groww_capstone.config import Settings
from groww_capstone.errors import AppError, StorageError, WindowError
from groww_capstone.feedback.service import WeeklyFeedbackService, WeeklyRunRequest
from groww_capstone.logging import log_event
from groww_capstone.models.common import new_id
from groww_capstone.models.enums import DatasetKind
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import IST, ensure_utc, iso_week_label, isoformat_utc, parse_iso_week, \
    parse_utc, utc_now

_log = logging.getLogger(__name__)
JOB_NAME = "weekly_pulse"
FINISHED = frozenset({"awaiting_approval", "insufficient_data", "blocked"})
TRIGGER_SOURCES = frozenset({"scheduler", "manual", "test", "evaluation"})
_WEEKLY_TRIGGER = {"scheduler": "scheduler", "manual": "manual", "test": "test",
                   "evaluation": "test"}


class SchedulerError(AppError):
    """Safe scheduler failure (invalid configuration or request)."""


# ------------------------------------------------------------------ schedule arithmetic
@dataclass(frozen=True)
class WeeklySchedule:
    weekday: int  # ISO weekday, 1 = Monday
    at: time
    tz_name: str

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.tz_name)

    @classmethod
    def from_settings(cls, settings: Settings) -> WeeklySchedule:
        hh, mm = settings.weekly_schedule_time.split(":")
        return cls(settings.weekly_schedule_weekday, time(int(hh), int(mm)),
                   settings.weekly_schedule_timezone)

    @property
    def spec(self) -> str:
        return f"weekday={self.weekday} {self.at.strftime('%H:%M')} {self.tz_name}"

    def _slot_on(self, local_day: date) -> datetime:
        return datetime.combine(local_day, self.at, tzinfo=self.tz).astimezone(UTC)

    def latest_slot(self, now: datetime) -> datetime:
        """The most recent slot instant ``<= now`` (UTC)."""
        local = ensure_utc(now).astimezone(self.tz)
        back = (local.isoweekday() - self.weekday) % 7
        slot = self._slot_on(local.date() - timedelta(days=back))
        if slot > ensure_utc(now):
            slot = self._slot_on(local.date() - timedelta(days=back + 7))
        return slot

    def next_slot(self, now: datetime) -> datetime:
        """The earliest slot instant ``> now`` (UTC)."""
        return self._slot_on(self.latest_slot(now).astimezone(self.tz).date() + timedelta(days=7))


def previous_complete_week(slot_utc: datetime) -> str:
    """The IST ISO week that ended before the slot's IST calendar day (year boundaries handled by
    ISO calendar arithmetic: e.g. a slot on Mon 2027-01-04 targets 2026-W53)."""
    slot_day = ensure_utc(slot_utc).astimezone(IST).date()
    return iso_week_label(slot_day - timedelta(days=7))


def week_end_instant(iso_week: str) -> datetime:
    """UTC instant at which the IST ISO week ends (next Monday 00:00 IST)."""
    _, sunday = parse_iso_week(iso_week)
    return datetime.combine(sunday + timedelta(days=1), time.min, tzinfo=IST).astimezone(UTC)


# ------------------------------------------------------------------ outcomes
@dataclass(frozen=True)
class TickOutcome:
    decision: str
    slot_key: str
    iso_week: str
    schedule_run_id: str | None
    status: str | None
    reason_code: str | None = None
    weekly_run_id: str | None = None
    attempt_count: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {**self.__dict__, "external_actions_executed": 0}


@dataclass(frozen=True)
class Freshness:
    live_review_total: int
    window_review_count: int
    newest_live_review_date: date | None
    latest_live_import_at: datetime | None
    reason_code: str | None  # None: fresh enough to analyse


def assess_live_freshness(storage: Storage, iso_week: str, *, slot_utc: datetime,
                          live_max_age_days: int) -> Freshness:
    start, end = parse_iso_week(iso_week)
    total = storage.reviews.count(DatasetKind.LIVE)
    window = len(storage.reviews.list_between(DatasetKind.LIVE, start, end))
    rng = storage.reviews.date_range(DatasetKind.LIVE)
    newest = rng[1] if rng else None
    rows = storage.db.query("SELECT MAX(created_at) AS m FROM review_imports"
                            " WHERE dataset_kind = 'live'")
    latest_import = parse_utc(rows[0]["m"]) if rows and rows[0]["m"] else None
    reason: str | None = None
    if total == 0 or newest is None:
        reason = "no_live_data"
    elif latest_import is None or latest_import < week_end_instant(iso_week):
        reason = "live_import_predates_week_end"  # the upload cannot cover the whole week
    elif (ensure_utc(slot_utc).astimezone(IST).date() - newest).days > live_max_age_days:
        reason = "stale_live_data"
    return Freshness(total, window, newest, latest_import, reason)


# ------------------------------------------------------------------ the scheduler
class WeeklyScheduler:
    def __init__(self, storage: Storage, service_factory: Callable[[], WeeklyFeedbackService],
                 schedule: WeeklySchedule, *, min_reviews: int, live_max_age_days: int,
                 lease: timedelta = timedelta(minutes=45), max_attempts: int = 3,
                 now: Callable[[], datetime] = utc_now) -> None:
        self.storage = storage
        self.service_factory = service_factory
        self.schedule = schedule
        self.min_reviews = min_reviews
        self.live_max_age_days = live_max_age_days
        self.lease = lease
        self.max_attempts = max_attempts
        self.now = now

    @classmethod
    def from_settings(cls, settings: Settings, storage: Storage,
                      service_factory: Callable[[], WeeklyFeedbackService],
                      now: Callable[[], datetime] = utc_now) -> WeeklyScheduler:
        return cls(storage, service_factory, WeeklySchedule.from_settings(settings),
                   min_reviews=settings.min_reviews_for_pulse,
                   live_max_age_days=settings.live_data_max_age_days,
                   lease=timedelta(minutes=settings.weekly_schedule_lease_minutes),
                   max_attempts=settings.weekly_schedule_max_attempts, now=now)

    # -------------------------------------------------------------- tick
    def tick(self, *, trigger_source: str = "scheduler", iso_week: str | None = None,
             mode: DatasetKind = DatasetKind.LIVE) -> TickOutcome:
        if trigger_source not in TRIGGER_SOURCES:
            raise SchedulerError("Unknown trigger source.")
        if mode is not DatasetKind.LIVE and trigger_source == "scheduler":
            raise SchedulerError("Scheduled runs analyse live review data only.")
        now = ensure_utc(self.now())
        slot = self.schedule.latest_slot(now)
        if iso_week is None:
            iso_week = previous_complete_week(slot)
        else:  # explicit backfill: must be a complete week
            try:
                start, _ = parse_iso_week(iso_week)
            except ValueError:
                raise SchedulerError("Expected an ISO week like 2026-W38.") from None
            iso_week = iso_week_label(start)
            if week_end_instant(iso_week) > now:
                raise SchedulerError("Only complete IST weeks can be scheduled.")
        slot_key = f"{JOB_NAME}:{mode.value}:{iso_week}"
        decision, row = self._claim(slot_key, iso_week, mode, slot, now, trigger_source)
        log_event(_log, "scheduler.tick", slot_key=slot_key, decision=decision,
                  iso_week=iso_week, schedule_run_id=row["schedule_run_id"] if row else None)
        if decision not in {"claimed", "recovered_stale", "retry_after_failure"}:
            return self._outcome(decision, slot_key, iso_week, row)
        assert row is not None
        return self._execute(row, decision, mode, trigger_source)

    def _claim(self, slot_key: str, iso_week: str, mode: DatasetKind, slot: datetime,
               now: datetime, trigger_source: str) -> tuple[str, sqlite3.Row | None]:
        start, end = parse_iso_week(iso_week)
        now_s, lease_s = isoformat_utc(now), isoformat_utc(now + self.lease)
        try:
            with self.storage.db.transaction() as conn:  # BEGIN IMMEDIATE: serialized claims
                row = conn.execute("SELECT * FROM scheduler_runs WHERE slot_key = ?",
                                   (slot_key,)).fetchone()
                if row is None:
                    rid = new_id("srun")
                    conn.execute(
                        "INSERT INTO scheduler_runs (schedule_run_id, slot_key, job_name, mode,"
                        " iso_week, window_start, window_end, scheduled_for, schedule_spec, status,"
                        " attempt_count, max_attempts, trigger_source, claimed_at, lease_expires_at,"
                        " min_reviews, created_at, updated_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?,'running',1,?,?,?,?,?,?,?)",
                        (rid, slot_key, JOB_NAME, mode.value, iso_week, start.isoformat(),
                         end.isoformat(), isoformat_utc(slot), self.schedule.spec,
                         self.max_attempts, trigger_source, now_s, lease_s, self.min_reviews,
                         now_s, now_s))
                    decision = "claimed"
                elif row["status"] in FINISHED:
                    decision = "duplicate_finished"
                elif row["status"] == "running" and parse_utc(row["lease_expires_at"]) > now:
                    decision = "duplicate_in_progress"
                elif row["attempt_count"] >= row["max_attempts"]:
                    if row["status"] == "running":  # dead worker, no attempts left
                        conn.execute(
                            "UPDATE scheduler_runs SET status = 'failed', reason_code ="
                            " 'lease_expired_attempts_exhausted', finished_at = ?, updated_at = ?"
                            " WHERE schedule_run_id = ? AND status = 'running'",
                            (now_s, now_s, row["schedule_run_id"]))
                    decision = "attempts_exhausted"
                else:
                    decision = ("recovered_stale" if row["status"] == "running"
                                else "retry_after_failure")
                    conn.execute(
                        "UPDATE scheduler_runs SET status = 'running', attempt_count ="
                        " attempt_count + 1, claimed_at = ?, lease_expires_at = ?, reason_code ="
                        " NULL, finished_at = NULL, trigger_source = ?, updated_at = ?"
                        " WHERE schedule_run_id = ?",
                        (now_s, lease_s, trigger_source, now_s, row["schedule_run_id"]))
                row = conn.execute("SELECT * FROM scheduler_runs WHERE slot_key = ?",
                                   (slot_key,)).fetchone()
                conn.execute(
                    "INSERT INTO scheduler_triggers (slot_key, schedule_run_id, triggered_at,"
                    " trigger_source, decision) VALUES (?,?,?,?,?)",
                    (slot_key, row["schedule_run_id"], now_s, trigger_source, decision))
                return decision, row
        except sqlite3.IntegrityError:  # lost an insert race on UNIQUE(slot_key)
            self._record_trigger(slot_key, now_s, trigger_source, "claim_lost")
            rows = self.storage.db.query("SELECT * FROM scheduler_runs WHERE slot_key = ?",
                                         (slot_key,))
            return "claim_lost", rows[0] if rows else None

    def _record_trigger(self, slot_key: str, now_s: str, source: str, decision: str) -> None:
        rows = self.storage.db.query(
            "SELECT schedule_run_id FROM scheduler_runs WHERE slot_key = ?", (slot_key,))
        self.storage.db.execute(
            "INSERT INTO scheduler_triggers (slot_key, schedule_run_id, triggered_at,"
            " trigger_source, decision) VALUES (?,?,?,?,?)",
            (slot_key, rows[0][0] if rows else None, now_s, source, decision))

    # -------------------------------------------------------------- execution
    def _external_counts(self) -> tuple[int, int]:
        a = self.storage.db.query("SELECT COUNT(*) n FROM approval_records"
                                  " WHERE approval_kind = 'action_authorization'")[0]["n"]
        e = self.storage.db.query("SELECT COUNT(*) n FROM external_executions")[0]["n"]
        return int(a), int(e)

    def _execute(self, row: sqlite3.Row, decision: str, mode: DatasetKind,
                 trigger_source: str) -> TickOutcome:
        rid, iso_week, attempt = row["schedule_run_id"], row["iso_week"], row["attempt_count"]
        slot = parse_utc(row["scheduled_for"])
        fields: dict[str, Any] = {}
        status, reason, weekly_run_id = "failed", None, None
        before = self._external_counts()
        try:
            if mode is DatasetKind.LIVE:
                fr = assess_live_freshness(self.storage, iso_week, slot_utc=slot,
                                           live_max_age_days=self.live_max_age_days)
                fields.update(
                    live_review_total=fr.live_review_total,
                    window_review_count=fr.window_review_count,
                    newest_live_review_date=(fr.newest_live_review_date.isoformat()
                                             if fr.newest_live_review_date else None),
                    latest_live_import_at=(isoformat_utc(fr.latest_live_import_at)
                                           if fr.latest_live_import_at else None))
                if fr.reason_code is not None:
                    status, reason = "insufficient_data", fr.reason_code
            if status != "insufficient_data":
                service = self.service_factory()
                out = service.run(WeeklyRunRequest(
                    mode, iso_week, trigger_source=_WEEKLY_TRIGGER[trigger_source],
                    min_reviews=self.min_reviews))
                weekly_run_id = out.run_id
                wr = self.storage.weekly.get(out.run_id)
                fields.update(eligible_review_count=out.eligible_review_count,
                              window_review_count=out.input_review_count,
                              pulse_outcome=out.pulse_outcome,
                              explainer_outcome=out.explainer_outcome,
                              recurring_question_groups=self._recurring_groups(wr))
                if out.status in FINISHED:
                    status = out.status
                    reason = wr["insufficient_reason"] if out.status == "insufficient_data" \
                        else None
                else:
                    status, reason = "failed", out.error_code or f"weekly_{out.status}"
            if self._external_counts() != before:
                status, reason = "failed", "external_action_invariant_violated"
        except Exception as exc:  # noqa: BLE001 - every failure becomes a safe terminal state
            status, reason = "failed", _error_code(exc)
        self._finish(rid, attempt, status, reason, weekly_run_id, fields)
        log_event(_log, "scheduler.finished", schedule_run_id=rid, status=status,
                  reason=reason, weekly_run_id=weekly_run_id, attempt=attempt)
        rows = self.storage.db.query("SELECT * FROM scheduler_runs WHERE schedule_run_id = ?",
                                     (rid,))
        return self._outcome(decision, row["slot_key"], iso_week, rows[0])

    def _recurring_groups(self, wr: sqlite3.Row | None) -> int | None:
        if wr is None or not wr["question_analysis_id"]:
            return None
        rows = self.storage.db.query(
            "SELECT triggered_group_count FROM question_frequency_analyses WHERE analysis_id = ?",
            (wr["question_analysis_id"],))
        return int(rows[0][0]) if rows else None

    def _finish(self, rid: str, attempt: int, status: str, reason: str | None,
                weekly_run_id: str | None, fields: dict[str, Any]) -> None:
        now_s = isoformat_utc(ensure_utc(self.now()))
        cols = ["status = ?", "reason_code = ?", "weekly_run_id = ?", "finished_at = ?",
                "updated_at = ?"]
        params: list[Any] = [status, reason, weekly_run_id, now_s, now_s]
        for k, v in fields.items():
            cols.append(f"{k} = ?")
            params.append(v)
        params += [rid, attempt]
        # Only the claim holder (same attempt, still running) may finish the slot.
        with self.storage.db.transaction() as conn:
            cur = conn.execute(
                f"UPDATE scheduler_runs SET {', '.join(cols)}"  # noqa: S608 - fixed column names
                " WHERE schedule_run_id = ? AND attempt_count = ? AND status = 'running'",
                tuple(params))
            if cur.rowcount != 1:
                log_event(_log, "scheduler.claim_superseded", schedule_run_id=rid,
                          attempt=attempt)

    @staticmethod
    def _outcome(decision: str, slot_key: str, iso_week: str,
                 row: sqlite3.Row | None) -> TickOutcome:
        return TickOutcome(
            decision=decision, slot_key=slot_key, iso_week=iso_week,
            schedule_run_id=row["schedule_run_id"] if row else None,
            status=row["status"] if row else None,
            reason_code=row["reason_code"] if row else None,
            weekly_run_id=row["weekly_run_id"] if row else None,
            attempt_count=row["attempt_count"] if row else None)


def _error_code(exc: BaseException) -> str:
    if isinstance(exc, WindowError):
        return "invalid_window"
    if isinstance(exc, StorageError):
        return "storage_error"
    if isinstance(exc, AppError):
        return "validation_failed"
    return "unexpected_error"


# ------------------------------------------------------------------ status (read-only)
def scheduler_status(storage: Storage, settings: Settings, now: datetime | None = None
                     ) -> dict[str, Any]:
    """Configuration + persisted evidence. The next run is reported as *computed* from the
    configuration only; nothing here claims an external trigger is actually configured."""
    now = ensure_utc(now or utc_now())
    schedule = WeeklySchedule.from_settings(settings)
    has_table = bool(storage.db.query(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'scheduler_runs'"))
    runs: list[dict[str, Any]] = []
    triggers: list[dict[str, Any]] = []
    if has_table:
        runs = [dict(r) for r in storage.db.query(
            "SELECT * FROM scheduler_runs ORDER BY claimed_at DESC LIMIT 20")]
        triggers = [dict(r) for r in storage.db.query(
            "SELECT * FROM scheduler_triggers ORDER BY trigger_id DESC LIMIT 20")]
    scheduler_triggered = [r for r in runs if r["trigger_source"] == "scheduler"]
    platform = settings.weekly_schedule_platform
    return {
        "schema_ready": has_table,
        "schedule_spec": schedule.spec,
        "target_rule": "previous complete Asia/Kolkata ISO week",
        "mode": "live",
        "platform_declared": platform,
        "external_trigger_configured": "not_declared" if platform == "none"
                                       else "declared_not_verified",
        "computed_next_slot_utc": isoformat_utc(schedule.next_slot(now)),
        "computed_next_target_week": previous_complete_week(schedule.next_slot(now)),
        "last_run": runs[0] if runs else None,
        "last_scheduler_triggered_run": scheduler_triggered[0] if scheduler_triggered else None,
        "recent_runs": runs,
        "recent_triggers": triggers,
        "external_actions_executed": 0,
    }
