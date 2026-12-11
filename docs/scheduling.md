# Weekly scheduling (Phase 9)

Status: **scheduling logic implemented and tested; no external trigger is configured anywhere.**
Configuring the trigger on the deployment platform is Phase 10.

## 1. Architecture — one mechanism

```
external trigger (cron process next to the dashboard, same SQLite volume)
        │  python -m groww_capstone.jobs.scheduler tick
        ▼
WeeklyScheduler.tick()                         src/groww_capstone/scheduling/weekly.py
  1. latest due slot  (default Monday 09:00 Asia/Kolkata)
  2. target = previous complete IST ISO week of the slot date
  3. claim scheduler_runs row  slot_key = weekly_pulse:live:<ISO week>   (UNIQUE, BEGIN IMMEDIATE)
       duplicate → recorded in scheduler_triggers and refused
  4. live freshness gate → explicit insufficient_data (reason code)
  5. WeeklyFeedbackService.run(live, week)  → themes, pulse, recurring questions, explainer
       (minimum review threshold enforced there; stops at the human approval gate)
  6. invariant: no new action authorization / execution, else the slot fails
  7. finish the slot (only the claim holder of the same attempt can finish it)
```

There is no in-process scheduler in Streamlit and no second scheduler implementation. The tick is
idempotent, so the trigger may fire exactly at the slot or more often (e.g. hourly); a missed
slot is caught up by the next tick (only the latest due slot — older missed weeks can be
backfilled manually with `--week`).

### Why a tick, not a long-running scheduler

* SQLite is the durable store and must be shared with the dashboard. A tick is a short process
  against the same database file, so no in-memory state can be lost.
* Restart recovery is a property of persisted state (lease), not of a running process.

## 2. Persistent records (migration 0007, additive)

| Table | Purpose |
|---|---|
| `scheduler_runs` | One row per slot: target week and window, schedule spec, status (`running`, `awaiting_approval`, `insufficient_data`, `blocked`, `failed`), attempt count / max attempts, lease, linked `weekly_run_id`, reason code, freshness evidence (live totals, window count, newest live review date, latest live import time), pulse/explainer outcome, recurring question groups. `external_actions_executed` is pinned to 0 by a CHECK constraint. |
| `scheduler_triggers` | Every trigger with its decision: `claimed`, `duplicate_finished`, `duplicate_in_progress`, `recovered_stale`, `retry_after_failure`, `attempts_exhausted`, `claim_lost`. |

A trigger makes finished rows (`awaiting_approval`, `insufficient_data`, `blocked`) immutable.
Schema v6 → v7 was necessary because slot-level idempotency, duplicate-trigger evidence and lease
recovery cannot be expressed with the existing `weekly_runs` row: a weekly run is keyed by its
dataset revision, so a changed live upload would otherwise create a second run for the same
scheduled week, and freshness failures happen before any weekly run exists.

## 3. Outcomes

| Situation | Outcome | Reason code |
|---|---|---|
| No live reviews at all (historical data is never substituted) | `insufficient_data` | `no_live_data` |
| Latest live upload happened before the target week ended | `insufficient_data` | `live_import_predates_week_end` |
| Newest live review older than `LIVE_DATA_MAX_AGE_DAYS` at the slot | `insufficient_data` | `stale_live_data` |
| Fewer eligible reviews than `MIN_REVIEWS_FOR_PULSE` | `insufficient_data` (weekly run exists) | `insufficient_reviews` |
| Valid data | `awaiting_approval` (pulse in review) | — |
| Exception / weekly run failed | `failed` (retried by later ticks up to max attempts) | safe code, e.g. `unexpected_error` |
| Worker died while running | lease expires → next tick `recovered_stale` | — |
| Attempts exhausted | `failed`, further ticks refused | `lease_expired_attempts_exhausted` |

Exception text is never stored or logged; logs carry IDs, codes and counts only
(`scheduler.tick`, `scheduler.finished`, `scheduler.claim_superseded`).

## 4. Configuration

| Variable | Default | Meaning |
|---|---|---|
| `WEEKLY_SCHEDULE_WEEKDAY` | `1` | ISO weekday of the slot (1 = Monday) |
| `WEEKLY_SCHEDULE_TIME` | `09:00` | HH:MM in the schedule timezone |
| `WEEKLY_SCHEDULE_TIMEZONE` | `Asia/Kolkata` | IANA timezone of the slot (weeks are always IST ISO weeks) |
| `WEEKLY_SCHEDULE_LEASE_MINUTES` | `45` | running-claim lease (bounded execution / restart recovery) |
| `WEEKLY_SCHEDULE_MAX_ATTEMPTS` | `3` | retries of a failed slot |
| `WEEKLY_SCHEDULE_PLATFORM` | `none` | declaration only (`none`, `container_cron`, `railway_cron`); the dashboard shows it as *declared, not verified* |
| `MIN_REVIEWS_FOR_PULSE`, `LIVE_DATA_MAX_AGE_DAYS` | `10`, `14` | existing weekly thresholds |

`DATABASE_URL` / `RUNTIME_DATA_DIR` must point the scheduler at the **same** database as the
dashboard.

## 5. Commands

```powershell
.\.venv\Scripts\python -m groww_capstone.jobs.scheduler tick                       # scheduled entry point
.\.venv\Scripts\python -m groww_capstone.jobs.scheduler tick --week 2026-W49 --trigger manual   # backfill
.\.venv\Scripts\python -m groww_capstone.jobs.scheduler status                     # config + persisted evidence
.\.venv\Scripts\python -m groww_capstone.jobs.scheduler next --now 2026-12-31T20:00:00Z
```

Exit codes: 0 for every honest outcome (including refused duplicates and insufficient data),
4 when the slot failed, 2 for invalid configuration.

## 6. Deployment (prepared, not configured)

Railway volumes are attached to a single service, and GitHub-hosted runners cannot reach a SQLite
file on a volume, so **a GitHub Actions `schedule:` cannot be used with the SQLite deployment** and
none is added. The deployment-compatible option is a cron process **inside the dashboard's
container** sharing its volume:

* `deploy/scheduler/crontab` — supercronic-format line: `30 3 * * 1` (UTC) = Monday 09:00 IST.
* `deploy/scheduler/run_weekly_tick.sh` — runs the tick with the container's environment.
* Phase 10 must add a process supervisor (or `supercronic deploy/scheduler/crontab &` before
  `streamlit run`) to the container image, mount the volume used by `RUNTIME_DATA_DIR`, and set
  `WEEKLY_SCHEDULE_PLATFORM=container_cron`. If PostgreSQL replaces SQLite later, a separate
  Railway cron service becomes possible.

Until a `scheduler_runs` row with `trigger_source = 'scheduler'` exists in the deployed database,
no scheduled execution has happened; the dashboard says so.

## 7. Evidence (2026-12-11)

* 22 scheduler tests (`tests/integration/test_phase9_scheduler.py`): controlled clock, isolated DBs,
  slot boundaries, timezone, ISO year transitions (2026-W53, 2025-W52, 2020-W53), duplicate and
  concurrent triggers (two connections), empty / stale / incomplete live data, insufficient
  count, valid data to the approval gate, restart recovery, bounded retries, failure reporting,
  immutability, the external-action invariant, CLI `next` / `status`.
* Runtime database, manual tick 2026-12-11T13:42:32Z: slot `weekly_pulse:live:2026-W49` →
  `insufficient_data` / `no_live_data` (the deployment has no live reviews); a second tick was
  refused as `duplicate_finished`. `trigger_source = manual` — not a scheduled execution.
* Evaluation database (`eval/results/phase9_evaluation_v1.json` → `scheduler`): same outcome.
