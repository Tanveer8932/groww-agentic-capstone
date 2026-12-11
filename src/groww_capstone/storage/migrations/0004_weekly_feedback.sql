-- migration-option: foreign_keys_off
-- Schema v4 — Phase 5: weekly review feedback loop and canonical explainers.
--
-- Additive. Only weekly_runs is rebuilt (SQLite cannot alter its CHECK constraint to add the
-- 'pending' and 'running' lifecycle states); the runner disables foreign keys for this migration,
-- runs it in one transaction, and requires PRAGMA foreign_key_check to be clean afterwards.
-- All other v1 weekly tables are extended with ALTER TABLE ADD COLUMN. Existing review, question,
-- draft, source, and approval rows are not touched. Migrations 0001-0003 are never edited.

-- ================================================================ weekly_runs (rebuilt)
CREATE TABLE weekly_runs_v4 (
    run_id               TEXT PRIMARY KEY,
    -- Run identity (idempotency): mode | ISO week | dataset revision | analysis revision |
    -- pipeline version. NULL only for legacy rows.
    run_key              TEXT UNIQUE CHECK (run_key IS NULL OR length(run_key) = 64),
    mode                 TEXT NOT NULL CHECK (mode IN ('historical','live')),
    iso_week             TEXT NOT NULL,
    window_start         TEXT NOT NULL,
    window_end           TEXT NOT NULL,
    as_of_date           TEXT NOT NULL,
    status               TEXT NOT NULL CHECK (status IN (
                            'pending','running','awaiting_approval','insufficient_data','blocked',
                            'failed','created','completed')),
    review_count         INTEGER NOT NULL CHECK (review_count >= 0),     -- reviews in the window
    eligible_review_count INTEGER CHECK (eligible_review_count IS NULL OR eligible_review_count >= 0),
    period_label         TEXT NOT NULL,
    insufficient_reason  TEXT,
    dataset_revision     TEXT CHECK (dataset_revision IS NULL OR length(dataset_revision) = 64),
    analysis_revision    INTEGER NOT NULL DEFAULT 1 CHECK (analysis_revision >= 1),
    rerun_of             TEXT REFERENCES weekly_runs(run_id) ON DELETE RESTRICT,
    min_reviews          INTEGER CHECK (min_reviews IS NULL OR min_reviews >= 1),
    trigger_source       TEXT NOT NULL DEFAULT 'manual'
                         CHECK (trigger_source IN ('manual','cli','scheduler','ui','test')),
    clustering_method    TEXT CHECK (clustering_method IS NULL OR clustering_method IN (
                            'deterministic_lexicon','llm_structured')),
    pulse_outcome        TEXT CHECK (pulse_outcome IS NULL OR pulse_outcome IN ('completed','incomplete')),
    pulse_incomplete_reason TEXT,
    explainer_outcome    TEXT CHECK (explainer_outcome IS NULL OR explainer_outcome IN (
                            'completed','blocked','not_applicable')),
    error_code           TEXT,
    llm_requests         INTEGER NOT NULL DEFAULT 0 CHECK (llm_requests >= 0),
    -- Phase 5 never performs external actions; Phase 7 owns delivery through the ledger.
    external_actions     INTEGER NOT NULL DEFAULT 0 CHECK (external_actions = 0),
    trace_json           TEXT NOT NULL DEFAULT '[]',          -- stages, codes, counts, IDs only
    started_at           TEXT,
    finished_at          TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    CHECK (window_end >= window_start),
    CHECK (mode <> 'historical' OR period_label LIKE 'Historical dataset%'),
    CHECK (status <> 'running' OR (started_at IS NOT NULL AND finished_at IS NULL)),
    CHECK (status <> 'insufficient_data' OR insufficient_reason IS NOT NULL)
);
INSERT INTO weekly_runs_v4 (run_id, mode, iso_week, window_start, window_end, as_of_date, status,
                            review_count, period_label, insufficient_reason, created_at, updated_at)
SELECT run_id, mode, iso_week, window_start, window_end, as_of_date, status, review_count,
       period_label, insufficient_reason, created_at, updated_at
  FROM weekly_runs;
DROP TABLE weekly_runs;
ALTER TABLE weekly_runs_v4 RENAME TO weekly_runs;
CREATE INDEX idx_weekly_runs_week ON weekly_runs (mode, iso_week);
CREATE INDEX idx_weekly_runs_status ON weekly_runs (status, created_at);

-- A finished run is history: it can never be re-opened or overwritten. Reruns are new rows.
CREATE TRIGGER trg_weekly_run_terminal
BEFORE UPDATE OF status ON weekly_runs
WHEN OLD.status IN ('awaiting_approval','insufficient_data','blocked','failed','completed')
 AND NEW.status <> OLD.status
BEGIN
    SELECT RAISE(ABORT, 'weekly run is in a terminal state');
END;

CREATE TRIGGER trg_weekly_run_identity_immutable
BEFORE UPDATE OF run_id, run_key, mode, iso_week, window_start, window_end, dataset_revision,
                 analysis_revision, rerun_of
ON weekly_runs
BEGIN
    SELECT RAISE(ABORT, 'weekly run identity is immutable');
END;

-- ================================================================ themes and memberships
ALTER TABLE themes ADD COLUMN theme_key TEXT;
ALTER TABLE themes ADD COLUMN review_count INTEGER CHECK (review_count IS NULL OR review_count >= 1);
ALTER TABLE themes ADD COLUMN low_rating_count INTEGER
    CHECK (low_rating_count IS NULL OR low_rating_count >= 0);
ALTER TABLE themes ADD COLUMN method TEXT;
ALTER TABLE themes ADD COLUMN signal_terms TEXT NOT NULL DEFAULT '';  -- lexicon terms, not text

ALTER TABLE theme_reviews ADD COLUMN run_id TEXT REFERENCES weekly_runs(run_id) ON DELETE CASCADE;
ALTER TABLE theme_reviews ADD COLUMN is_primary INTEGER NOT NULL DEFAULT 1 CHECK (is_primary IN (0,1));
ALTER TABLE theme_reviews ADD COLUMN matched_terms TEXT NOT NULL DEFAULT '';
-- A review is counted in at most one primary theme per run.
CREATE UNIQUE INDEX uq_theme_reviews_primary ON theme_reviews (run_id, review_id)
    WHERE is_primary = 1 AND run_id IS NOT NULL;

CREATE TRIGGER trg_theme_review_same_run
BEFORE INSERT ON theme_reviews
WHEN NEW.run_id IS NOT NULL
 AND NEW.run_id <> (SELECT run_id FROM themes WHERE theme_id = NEW.theme_id)
BEGIN
    SELECT RAISE(ABORT, 'theme membership belongs to another run');
END;

-- Which reviews a run considered, and why any were excluded (opaque IDs and codes only).
CREATE TABLE weekly_run_reviews (
    run_id               TEXT NOT NULL REFERENCES weekly_runs(run_id) ON DELETE CASCADE,
    review_id            TEXT NOT NULL REFERENCES reviews(review_id) ON DELETE RESTRICT,
    eligible             INTEGER NOT NULL CHECK (eligible IN (0,1)),
    exclusion_reason     TEXT,
    primary_theme_id     TEXT REFERENCES themes(theme_id) ON DELETE SET NULL,
    unclassified         INTEGER NOT NULL DEFAULT 0 CHECK (unclassified IN (0,1)),
    PRIMARY KEY (run_id, review_id),
    CHECK ((eligible = 1) = (exclusion_reason IS NULL)),
    CHECK (NOT (unclassified = 1 AND primary_theme_id IS NOT NULL)),
    CHECK (eligible = 1 OR (primary_theme_id IS NULL AND unclassified = 0))
);

-- ================================================================ recurring confusion
CREATE TABLE weekly_confusions (
    confusion_id         TEXT PRIMARY KEY,
    run_id               TEXT NOT NULL REFERENCES weekly_runs(run_id) ON DELETE CASCADE,
    category             TEXT NOT NULL,
    description          TEXT NOT NULL,
    factual_topic        TEXT,
    review_ids_json      TEXT NOT NULL,
    review_count         INTEGER NOT NULL CHECK (review_count >= 1),
    theme_ids_json       TEXT NOT NULL DEFAULT '[]',
    kinds_json           TEXT NOT NULL DEFAULT '{}',
    candidate_source_ids_json TEXT NOT NULL DEFAULT '[]',
    evidence_sufficient  INTEGER NOT NULL CHECK (evidence_sufficient IN (0,1)),
    selected_for_explainer INTEGER NOT NULL DEFAULT 0 CHECK (selected_for_explainer IN (0,1)),
    created_at           TEXT NOT NULL,
    UNIQUE (run_id, category)
);

-- ================================================================ pulse revisions
ALTER TABLE weekly_pulses ADD COLUMN structured_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE weekly_pulses ADD COLUMN reviewer_verdict TEXT
    CHECK (reviewer_verdict IS NULL OR reviewer_verdict IN ('pass','fail'));
ALTER TABLE weekly_pulses ADD COLUMN generation TEXT;

CREATE TRIGGER trg_weekly_pulse_content_immutable
BEFORE UPDATE OF pulse_id, run_id, revision, author, body_markdown, word_count, content_sha256,
                 structured_json
ON weekly_pulses
BEGIN
    SELECT RAISE(ABORT, 'pulse revisions are append-only');
END;

ALTER TABLE pulse_quotes ADD COLUMN theme_id TEXT REFERENCES themes(theme_id) ON DELETE RESTRICT;
ALTER TABLE pulse_quotes ADD COLUMN start_offset INTEGER CHECK (start_offset IS NULL OR start_offset >= 0);
ALTER TABLE pulse_quotes ADD COLUMN end_offset INTEGER;
ALTER TABLE pulse_quotes ADD COLUMN review_text_sha256 TEXT
    CHECK (review_text_sha256 IS NULL OR length(review_text_sha256) = 64);

ALTER TABLE pulse_action_ideas ADD COLUMN evidence_review_ids_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE pulse_action_ideas ADD COLUMN action_key TEXT;

-- ================================================================ canonical explainers
ALTER TABLE canonical_explainers ADD COLUMN run_id TEXT REFERENCES weekly_runs(run_id) ON DELETE RESTRICT;
ALTER TABLE canonical_explainers ADD COLUMN confusion_id TEXT;
ALTER TABLE canonical_explainers ADD COLUMN title TEXT;
ALTER TABLE canonical_explainers ADD COLUMN summary TEXT;
ALTER TABLE canonical_explainers ADD COLUMN factual_topic TEXT;
ALTER TABLE canonical_explainers ADD COLUMN scheme_id TEXT;
ALTER TABLE canonical_explainers ADD COLUMN plan_type TEXT
    CHECK (plan_type IS NULL OR plan_type IN ('direct','regular','not_applicable'));
ALTER TABLE canonical_explainers ADD COLUMN related_review_ids_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE canonical_explainers ADD COLUMN generation TEXT;
ALTER TABLE canonical_explainers ADD COLUMN reviewer_verdict TEXT
    CHECK (reviewer_verdict IS NULL OR reviewer_verdict IN ('pass','fail'));
CREATE INDEX idx_explainers_topic ON canonical_explainers (topic_key, status);

CREATE TRIGGER trg_explainer_content_immutable
BEFORE UPDATE OF explainer_id, revision, topic_key, scheme_name, bullets_json, bullet_count,
                 content_sha256, run_id, title, summary, scheme_id, plan_type
ON canonical_explainers
BEGIN
    SELECT RAISE(ABORT, 'explainer revisions are append-only');
END;

ALTER TABLE explainer_sources ADD COLUMN source_revision INTEGER;
ALTER TABLE explainer_sources ADD COLUMN official_url TEXT;
ALTER TABLE explainer_sources ADD COLUMN last_checked_at TEXT;

-- Claim-level evidence: which chunk span of which source revision supports each bullet.
CREATE TABLE explainer_claims (
    explainer_id         TEXT NOT NULL,
    revision             INTEGER NOT NULL,
    bullet_index         INTEGER NOT NULL CHECK (bullet_index BETWEEN 0 AND 5),
    chunk_id             TEXT NOT NULL,
    source_id            TEXT NOT NULL REFERENCES sources(source_id) ON DELETE RESTRICT,
    source_revision      INTEGER NOT NULL CHECK (source_revision >= 1),
    start_offset         INTEGER NOT NULL CHECK (start_offset >= 0),
    end_offset           INTEGER NOT NULL CHECK (end_offset >= start_offset),
    PRIMARY KEY (explainer_id, revision, bullet_index),
    FOREIGN KEY (explainer_id, revision) REFERENCES canonical_explainers(explainer_id, revision)
        ON DELETE CASCADE
);

-- The explainer result of a run: completed (points at a revision) or blocked (reason codes).
CREATE TABLE weekly_explainer_outcomes (
    run_id               TEXT PRIMARY KEY REFERENCES weekly_runs(run_id) ON DELETE CASCADE,
    outcome              TEXT NOT NULL CHECK (outcome IN ('completed','blocked','not_applicable')),
    topic_key            TEXT,
    confusion_id         TEXT REFERENCES weekly_confusions(confusion_id) ON DELETE SET NULL,
    explainer_id         TEXT,
    explainer_revision   INTEGER,
    reason_codes         TEXT NOT NULL DEFAULT '',
    available_source_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at           TEXT NOT NULL,
    CHECK ((outcome = 'completed') = (explainer_id IS NOT NULL AND explainer_revision IS NOT NULL)),
    FOREIGN KEY (explainer_id, explainer_revision)
        REFERENCES canonical_explainers(explainer_id, revision) ON DELETE RESTRICT
);

-- ================================================================ weekly reviewer findings
CREATE TABLE weekly_reviewer_findings (
    finding_id           TEXT PRIMARY KEY,
    run_id               TEXT NOT NULL REFERENCES weekly_runs(run_id) ON DELETE CASCADE,
    artifact             TEXT NOT NULL CHECK (artifact IN ('pulse','explainer')),
    revision             INTEGER,
    check_name           TEXT NOT NULL,
    passed               INTEGER NOT NULL CHECK (passed IN (0,1)),
    severity             TEXT NOT NULL CHECK (severity IN ('blocking','warning')),
    code                 TEXT NOT NULL,
    created_at           TEXT NOT NULL
);
CREATE INDEX idx_weekly_findings_run ON weekly_reviewer_findings (run_id, artifact);
