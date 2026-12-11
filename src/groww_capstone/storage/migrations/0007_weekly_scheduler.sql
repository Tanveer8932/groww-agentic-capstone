-- Phase 9: persistent weekly scheduler records (additive; no existing table is changed).
--
-- One row per scheduled slot (job + mode + target ISO week). UNIQUE(slot_key) is the
-- duplicate-trigger / concurrent-trigger guard: only one process can claim a slot. A lease
-- (lease_expires_at) bounds a running claim; an expired lease may be reclaimed (restart
-- recovery). Every trigger, including refused duplicates, is recorded in scheduler_triggers.
-- The scheduler never authorizes or executes external actions: external_actions_executed is
-- pinned to 0 by a CHECK constraint.

CREATE TABLE scheduler_runs (
    schedule_run_id        TEXT PRIMARY KEY,
    slot_key               TEXT NOT NULL UNIQUE,
    job_name               TEXT NOT NULL CHECK (job_name IN ('weekly_pulse')),
    mode                   TEXT NOT NULL CHECK (mode IN ('live','historical')),
    iso_week               TEXT NOT NULL,
    window_start           TEXT NOT NULL,
    window_end             TEXT NOT NULL,
    scheduled_for          TEXT NOT NULL,          -- UTC instant of the schedule slot
    schedule_spec          TEXT NOT NULL,          -- e.g. 'weekday=1 09:00 Asia/Kolkata'
    status                 TEXT NOT NULL CHECK (status IN (
                              'running','awaiting_approval','insufficient_data','blocked',
                              'failed')),
    attempt_count          INTEGER NOT NULL DEFAULT 1 CHECK (attempt_count >= 1),
    max_attempts           INTEGER NOT NULL CHECK (max_attempts >= 1),
    trigger_source         TEXT NOT NULL CHECK (trigger_source IN (
                              'scheduler','manual','test','evaluation')),
    claimed_at             TEXT NOT NULL,
    lease_expires_at       TEXT NOT NULL,
    finished_at            TEXT,
    weekly_run_id          TEXT REFERENCES weekly_runs(run_id) ON DELETE RESTRICT,
    reason_code            TEXT,                   -- insufficient-data / failure code
    live_review_total      INTEGER CHECK (live_review_total IS NULL OR live_review_total >= 0),
    window_review_count    INTEGER CHECK (window_review_count IS NULL OR window_review_count >= 0),
    eligible_review_count  INTEGER CHECK (eligible_review_count IS NULL OR eligible_review_count >= 0),
    min_reviews            INTEGER NOT NULL CHECK (min_reviews >= 1),
    newest_live_review_date TEXT,
    latest_live_import_at  TEXT,
    pulse_outcome          TEXT,
    explainer_outcome      TEXT,
    recurring_question_groups INTEGER CHECK (recurring_question_groups IS NULL
                                             OR recurring_question_groups >= 0),
    external_actions_executed INTEGER NOT NULL DEFAULT 0 CHECK (external_actions_executed = 0),
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);
CREATE INDEX ix_scheduler_runs_week ON scheduler_runs (job_name, iso_week);

CREATE TABLE scheduler_triggers (
    trigger_id             INTEGER PRIMARY KEY AUTOINCREMENT,
    slot_key               TEXT NOT NULL,
    schedule_run_id        TEXT REFERENCES scheduler_runs(schedule_run_id) ON DELETE RESTRICT,
    triggered_at           TEXT NOT NULL,
    trigger_source         TEXT NOT NULL CHECK (trigger_source IN (
                              'scheduler','manual','test','evaluation')),
    decision               TEXT NOT NULL CHECK (decision IN (
                              'claimed','duplicate_finished','duplicate_in_progress',
                              'recovered_stale','retry_after_failure','attempts_exhausted',
                              'claim_lost'))
);
CREATE INDEX ix_scheduler_triggers_slot ON scheduler_triggers (slot_key, trigger_id);

-- Terminal scheduler rows are immutable (a finished slot is evidence, never rewritten), except
-- that a 'failed' row may be re-claimed for a bounded retry.
CREATE TRIGGER trg_scheduler_runs_terminal_immutable
BEFORE UPDATE ON scheduler_runs
WHEN OLD.status IN ('awaiting_approval','insufficient_data','blocked')
BEGIN
    SELECT RAISE(ABORT, 'finished scheduler runs are immutable');
END;
