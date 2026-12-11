"""Phase 9: weekly scheduler (controlled clock, isolated temporary databases).

All review fixtures are SYNTHETIC (tests/fixtures/phase5.py). Where a test imports them with
``dataset_kind='live'`` it does so only inside a temporary database to exercise the live-mode
code path; nothing here is presented as genuine Play Store data.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest

from fixtures import phase5
from groww_capstone.models.enums import DatasetKind
from groww_capstone.scheduling.weekly import (
    SchedulerError,
    WeeklySchedule,
    WeeklyScheduler,
    previous_complete_week,
    scheduler_status,
    week_end_instant,
)
from groww_capstone.storage.db import Database
from groww_capstone.storage.repositories import Storage

L = DatasetKind.LIVE
MON_0900_IST = WeeklySchedule(1, time(9, 0), "Asia/Kolkata")
# Target week 2026-W10 = Mon 2026-03-02 .. Sun 2026-03-08 (IST). Slot: Mon 2026-03-09 09:00 IST.
SLOT = datetime(2026, 3, 9, 3, 30, tzinfo=UTC)
TICK_AT = SLOT + timedelta(minutes=1)
IMPORT_AT = datetime(2026, 3, 9, 1, 0, tzinfo=UTC)  # after the week ended (2026-03-08 18:30Z)


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def _scheduler(storage: Storage, corpus, clock: Clock, *, factory=None,  # type: ignore[no-untyped-def]
               min_reviews: int = 5, lease: timedelta = timedelta(minutes=45),
               max_attempts: int = 3) -> WeeklyScheduler:
    factory = factory or (lambda: phase5.service(storage, corpus.knowledge, now=clock.at,
                                                 min_reviews=min_reviews))
    return WeeklyScheduler(storage, factory, MON_0900_IST, min_reviews=min_reviews,
                           live_max_age_days=14, lease=lease, max_attempts=max_attempts,
                           now=clock)


@pytest.fixture
def corpus(tmp_path: Path, storage: Storage):  # type: ignore[no-untyped-def]
    return phase5.build_corpus(tmp_path, storage)


def _count(storage: Storage, table: str) -> int:
    return storage.db.query(f"SELECT COUNT(*) n FROM {table}")[0]["n"]  # noqa: S608


def _triggers(storage: Storage) -> list[str]:
    return [r["decision"] for r in storage.db.query(
        "SELECT decision FROM scheduler_triggers ORDER BY trigger_id")]


# ------------------------------------------------------------------ schedule arithmetic
def test_slot_boundaries_and_timezone() -> None:
    # 08:59 IST Monday: this Monday's slot is not yet due -> previous Monday's slot
    before = datetime(2026, 3, 9, 3, 29, tzinfo=UTC)
    assert MON_0900_IST.latest_slot(before) == SLOT - timedelta(days=7)
    assert MON_0900_IST.latest_slot(SLOT) == SLOT  # exactly 09:00 IST is due
    assert MON_0900_IST.next_slot(SLOT) == SLOT + timedelta(days=7)
    assert MON_0900_IST.next_slot(before) == SLOT
    # Sunday 22:00 UTC is already Monday 03:30 IST, still before the 09:00 slot
    assert MON_0900_IST.latest_slot(datetime(2026, 3, 8, 22, 0, tzinfo=UTC)) == SLOT - timedelta(7)
    # a non-IST schedule timezone is honoured for the slot instant
    utc_sched = WeeklySchedule(1, time(9, 0), "UTC")
    assert utc_sched.latest_slot(datetime(2026, 3, 9, 9, 0, tzinfo=UTC)) == \
        datetime(2026, 3, 9, 9, 0, tzinfo=UTC)
    assert MON_0900_IST.spec == "weekday=1 09:00 Asia/Kolkata"


def test_previous_complete_ist_week_selection() -> None:
    assert previous_complete_week(SLOT) == "2026-W10"
    # any day of the following week targets the same completed week
    for days in range(0, 7):
        assert previous_complete_week(SLOT + timedelta(days=days)) == "2026-W10"
    assert week_end_instant("2026-W10") == datetime(2026, 3, 8, 18, 30, tzinfo=UTC)


@pytest.mark.parametrize(("slot_local_day", "expected"), [
    (date(2027, 1, 4), "2026-W53"),   # 2026 is a 53-week ISO year
    (date(2026, 1, 5), "2026-W01"),   # W01 starts Mon 2025-12-29 (previous calendar year)
    (date(2021, 1, 4), "2020-W53"),
    (date(2025, 12, 29), "2025-W52"),  # slot Monday is already in ISO 2026-W01
])
def test_iso_year_transitions(slot_local_day: date, expected: str) -> None:
    slot = MON_0900_IST._slot_on(slot_local_day)
    assert previous_complete_week(slot) == expected


# ------------------------------------------------------------------ normal execution
def test_normal_monday_execution_reaches_approval_gate(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS, dataset=L, now=IMPORT_AT)
    clock = Clock(TICK_AT)
    out = _scheduler(storage, corpus, clock).tick()
    assert (out.decision, out.status, out.iso_week) == ("claimed", "awaiting_approval", "2026-W10")
    row = storage.db.query("SELECT * FROM scheduler_runs")[0]
    assert row["slot_key"] == "weekly_pulse:live:2026-W10" and row["attempt_count"] == 1
    assert row["window_start"] == "2026-03-02" and row["window_end"] == "2026-03-08"
    assert row["window_review_count"] == 12 and row["eligible_review_count"] == 12
    assert row["pulse_outcome"] == "completed" and row["external_actions_executed"] == 0
    assert row["newest_live_review_date"] == "2026-03-07"
    wr = storage.weekly.get(out.weekly_run_id)
    assert (wr["mode"], wr["trigger_source"], wr["status"]) == ("live", "scheduler",
                                                                 "awaiting_approval")
    pulse = storage.weekly.pulse(out.weekly_run_id)
    assert pulse["status"] == "in_review"  # stops at the human approval gate
    # nothing is approved, authorized or executed
    assert _count(storage, "approval_records") == 0
    assert _count(storage, "external_executions") == 0
    assert _triggers(storage) == ["claimed"]


def test_duplicate_trigger_is_refused_without_rerun(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS, dataset=L, now=IMPORT_AT)
    clock = Clock(TICK_AT)
    sched = _scheduler(storage, corpus, clock)
    first = sched.tick()
    clock.at = TICK_AT + timedelta(hours=2)
    second = sched.tick()
    manual = sched.tick(trigger_source="manual", iso_week="2026-w10")  # same slot, other spelling
    assert second.decision == manual.decision == "duplicate_finished"
    assert second.schedule_run_id == first.schedule_run_id
    assert _count(storage, "weekly_runs") == 1 and _count(storage, "scheduler_runs") == 1
    assert _triggers(storage) == ["claimed", "duplicate_finished", "duplicate_finished"]


def test_concurrent_triggers_claim_once(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS, dataset=L, now=IMPORT_AT)
    clock = Clock(TICK_AT)
    entered, release = threading.Event(), threading.Event()

    def slow_factory():  # type: ignore[no-untyped-def]
        entered.set()
        release.wait(10)
        return phase5.service(storage, corpus.knowledge, now=clock.at)

    other_db = Database(storage.db.path)  # a second connection = a second process's view
    other = Storage(other_db)
    results: dict[str, object] = {}
    t = threading.Thread(target=lambda: results.__setitem__(
        "a", _scheduler(storage, corpus, clock, factory=slow_factory).tick()))
    t.start()
    assert entered.wait(10)
    results["b"] = _scheduler(other, corpus, clock).tick()
    release.set()
    t.join(30)
    other.close()
    assert results["a"].decision == "claimed" and results["a"].status == "awaiting_approval"  # type: ignore[attr-defined]
    assert results["b"].decision == "duplicate_in_progress"  # type: ignore[attr-defined]
    assert _count(storage, "weekly_runs") == 1 and _count(storage, "scheduler_runs") == 1


def test_unique_slot_constraint_backs_the_claim(storage) -> None:  # type: ignore[no-untyped-def]
    now = "2026-03-09T03:31:00.000000Z"
    sql = ("INSERT INTO scheduler_runs (schedule_run_id, slot_key, job_name, mode, iso_week,"
           " window_start, window_end, scheduled_for, schedule_spec, status, max_attempts,"
           " trigger_source, claimed_at, lease_expires_at, min_reviews, created_at, updated_at)"
           " VALUES (?, 'weekly_pulse:live:2026-W10', 'weekly_pulse', 'live', '2026-W10',"
           " '2026-03-02', '2026-03-08', ?, 's', 'running', 3, 'scheduler', ?, ?, 5, ?, ?)")
    storage.db.execute(sql, ("srun_a", now, now, now, now, now))
    with pytest.raises(sqlite3.IntegrityError):
        storage.db.execute(sql, ("srun_b", now, now, now, now, now))
    with pytest.raises(sqlite3.IntegrityError):  # the scheduler can never record an execution
        storage.db.execute("UPDATE scheduler_runs SET external_actions_executed = 1")


# ------------------------------------------------------------------ data sufficiency / freshness
def test_empty_live_dataset_never_uses_historical_reviews(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS, dataset=DatasetKind.HISTORICAL)
    out = _scheduler(storage, corpus, Clock(TICK_AT)).tick()
    assert (out.status, out.reason_code) == ("insufficient_data", "no_live_data")
    assert out.weekly_run_id is None and _count(storage, "weekly_runs") == 0
    row = storage.db.query("SELECT * FROM scheduler_runs")[0]
    assert row["live_review_total"] == 0 and row["window_review_count"] == 0


def test_live_import_before_week_end_is_incomplete(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    early = datetime(2026, 3, 7, 12, 0, tzinfo=UTC)  # Saturday: the week had not ended
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS[:10], dataset=L, now=early)
    # review_imports.created_at uses the real clock; place the upload on that Saturday
    storage.db.execute("UPDATE review_imports SET created_at = ?",
                       ("2026-03-07T12:00:00.000000Z",))
    out = _scheduler(storage, corpus, Clock(TICK_AT)).tick()
    assert (out.status, out.reason_code) == ("insufficient_data", "live_import_predates_week_end")
    assert _count(storage, "weekly_runs") == 0


def test_stale_live_dataset(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    # live data only from an older week; the target week (2026-W12) has no fresh reviews
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS, dataset=L,
                       now=datetime(2026, 3, 23, 1, 0, tzinfo=UTC))
    clock = Clock(SLOT + timedelta(days=14, minutes=1))  # slot Mon 2026-03-23 -> 2026-W12
    out = _scheduler(storage, corpus, clock).tick()
    assert out.iso_week == "2026-W12"
    assert (out.status, out.reason_code) == ("insufficient_data", "stale_live_data")
    row = storage.db.query("SELECT * FROM scheduler_runs")[0]
    assert row["newest_live_review_date"] == "2026-03-07" and row["window_review_count"] == 0


def test_insufficient_review_count_uses_weekly_threshold(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS[:4], dataset=L, now=IMPORT_AT)
    out = _scheduler(storage, corpus, Clock(TICK_AT), min_reviews=10).tick()
    assert (out.status, out.reason_code) == ("insufficient_data", "insufficient_reviews")
    wr = storage.weekly.get(out.weekly_run_id)
    assert wr["status"] == "insufficient_data" and storage.weekly.pulse(out.weekly_run_id) is None


# ------------------------------------------------------------------ recovery and failures
def test_restart_recovery_reclaims_expired_lease(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS, dataset=L, now=IMPORT_AT)
    clock = Clock(TICK_AT)

    class Crash(BaseException):  # simulates the worker process dying mid-run
        pass

    def crashing():  # type: ignore[no-untyped-def]
        raise Crash()

    with pytest.raises(Crash):
        _scheduler(storage, corpus, clock, factory=crashing).tick()
    row = storage.db.query("SELECT * FROM scheduler_runs")[0]
    assert row["status"] == "running"  # left behind by the dead worker
    clock.at = TICK_AT + timedelta(minutes=10)  # lease still valid: refused
    assert _scheduler(storage, corpus, clock).tick().decision == "duplicate_in_progress"
    clock.at = TICK_AT + timedelta(minutes=50)  # lease expired: reclaimed
    out = _scheduler(storage, corpus, clock).tick()
    assert (out.decision, out.status, out.attempt_count) == ("recovered_stale",
                                                              "awaiting_approval", 2)
    assert _triggers(storage) == ["claimed", "duplicate_in_progress", "recovered_stale"]
    assert _count(storage, "weekly_runs") == 1


def test_failure_is_reported_retried_and_bounded(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS, dataset=L, now=IMPORT_AT)
    clock = Clock(TICK_AT)

    def broken():  # type: ignore[no-untyped-def]
        raise RuntimeError("index unavailable: secret detail must not be stored")

    for i in range(2):
        out = _scheduler(storage, corpus, clock, factory=broken).tick()
        assert (out.status, out.reason_code, out.attempt_count) == ("failed", "unexpected_error",
                                                                    i + 1)
        clock.at += timedelta(hours=1)
    out = _scheduler(storage, corpus, clock).tick()  # third attempt succeeds
    assert (out.decision, out.status, out.attempt_count) == ("retry_after_failure",
                                                              "awaiting_approval", 3)
    dump = json.dumps([dict(r) for r in storage.db.query("SELECT * FROM scheduler_runs")])
    assert "secret detail" not in dump


def test_attempts_exhausted_stops_retrying(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS, dataset=L, now=IMPORT_AT)
    clock = Clock(TICK_AT)

    def broken():  # type: ignore[no-untyped-def]
        raise RuntimeError("boom")

    for _ in range(2):
        _scheduler(storage, corpus, clock, factory=broken, max_attempts=2).tick()
        clock.at += timedelta(hours=1)
    out = _scheduler(storage, corpus, clock, max_attempts=2).tick()
    assert out.decision == "attempts_exhausted" and out.status == "failed"
    assert _count(storage, "weekly_runs") == 0


def test_finished_slot_is_immutable(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    out = _scheduler(storage, corpus, Clock(TICK_AT)).tick()  # no live data
    assert out.status == "insufficient_data"
    with pytest.raises(sqlite3.IntegrityError):
        storage.db.execute("UPDATE scheduler_runs SET status = 'running'")


def test_external_action_invariant_guard(tmp_path, storage, corpus, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS, dataset=L, now=IMPORT_AT)
    sched = _scheduler(storage, corpus, Clock(TICK_AT))
    calls = iter([(0, 0), (1, 0)])  # an authorization "appeared" during the run
    monkeypatch.setattr(sched, "_external_counts", lambda: next(calls))
    out = sched.tick()
    assert (out.status, out.reason_code) == ("failed", "external_action_invariant_violated")


def test_scheduler_refuses_historical_mode_and_incomplete_weeks(storage, corpus) -> None:  # type: ignore[no-untyped-def]
    sched = _scheduler(storage, corpus, Clock(TICK_AT))
    with pytest.raises(SchedulerError):
        sched.tick(mode=DatasetKind.HISTORICAL)
    with pytest.raises(SchedulerError):
        sched.tick(trigger_source="manual", iso_week="2026-W11")  # current week, not complete
    with pytest.raises(SchedulerError):
        sched.tick(trigger_source="cron-from-browser")
    assert _count(storage, "scheduler_runs") == 0


def test_status_reports_evidence_not_configuration(tmp_path, storage, corpus) -> None:  # type: ignore[no-untyped-def]
    from groww_capstone.config import load_settings

    settings = load_settings(_env_file=None, runtime_data_dir=tmp_path / "rt",
                             weekly_schedule_platform="container_cron")
    st = scheduler_status(storage, settings, now=TICK_AT)
    assert st["last_run"] is None and st["last_scheduler_triggered_run"] is None
    assert st["external_trigger_configured"] == "declared_not_verified"
    assert st["computed_next_slot_utc"] == "2026-03-16T03:30:00.000000Z"
    _scheduler(storage, corpus, Clock(TICK_AT)).tick()
    st = scheduler_status(storage, settings, now=TICK_AT)
    assert st["last_scheduler_triggered_run"]["status"] == "insufficient_data"


def test_cli_next_and_status(clean_env, monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    from groww_capstone.jobs import scheduler as cli

    assert cli.run(["next", "--now", "2026-12-31T20:00:00Z"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["computed_next_slot_utc"] == "2027-01-04T03:30:00.000000Z"
    assert out["computed_next_target_week"] == "2026-W53"
    assert cli.run(["status"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["schema_ready"] is True and st["external_trigger_configured"] == "not_declared"
