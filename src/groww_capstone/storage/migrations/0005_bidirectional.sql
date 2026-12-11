-- Schema v5 — Phase 6: bidirectional loop integration.
--
-- Additive only (no table rebuild, foreign keys stay on). Existing review, question, draft,
-- weekly-run, pulse, explainer, source and approval rows are not modified. Migrations 0001-0004
-- are never edited.
--
-- Direction A (investor questions -> weekly pulse): question scope metadata, per-week semantic
-- frequency analyses and their groups, and the question-dataset part of the weekly run identity.
-- Direction B (canonical explainers -> investor replies): explainer origin, every explainer topic
-- a run attempted, and an append-only canonical reuse log.

-- ================================================================ question scope (eligibility)
-- The orchestrator's scope category and route, recorded at completion. Frequency analysis counts
-- only factual, supported mutual-fund questions (never advice, account-specific, injection,
-- out-of-scope or unsupported-topic questions). NULL for rows completed before Phase 6.
ALTER TABLE investor_questions ADD COLUMN scope_category TEXT;
ALTER TABLE investor_questions ADD COLUMN route TEXT;

-- ================================================================ frequency analyses
CREATE TABLE question_frequency_analyses (
    analysis_id          TEXT PRIMARY KEY,               -- stable: week|synthetic|version|fingerprint
    iso_week             TEXT NOT NULL,                  -- Asia/Kolkata ISO week
    include_synthetic    INTEGER NOT NULL CHECK (include_synthetic IN (0,1)),  -- 1 = demonstration
    grouping_version     TEXT NOT NULL,
    occurrence_fingerprint TEXT NOT NULL CHECK (length(occurrence_fingerprint) = 64),
    eligible_occurrence_count INTEGER NOT NULL CHECK (eligible_occurrence_count >= 0),
    group_count          INTEGER NOT NULL CHECK (group_count >= 0),
    triggered_group_count INTEGER NOT NULL CHECK (triggered_group_count >= 0),
    threshold            INTEGER NOT NULL CHECK (threshold = 5),
    embedder             TEXT NOT NULL,
    similarity_threshold REAL NOT NULL,
    created_at           TEXT NOT NULL,
    UNIQUE (iso_week, include_synthetic, grouping_version, occurrence_fingerprint)
);

CREATE TABLE question_group_results (
    analysis_id          TEXT NOT NULL REFERENCES question_frequency_analyses(analysis_id)
                              ON DELETE CASCADE,
    group_id             TEXT NOT NULL,                  -- stable across analyses of the week
    rank                 INTEGER NOT NULL CHECK (rank >= 1),
    iso_week             TEXT NOT NULL,
    representative_question TEXT NOT NULL,               -- sanitized, re-scanned, or code-owned
    display_label        TEXT NOT NULL,                  -- code-owned
    normalized_intent    TEXT NOT NULL,                  -- topic|facet|scheme|plan tokens
    topic                TEXT NOT NULL,
    facet                TEXT NOT NULL,
    scheme_id            TEXT,
    plan_type            TEXT CHECK (plan_type IS NULL OR plan_type IN ('direct','regular')),
    occurrence_count     INTEGER NOT NULL CHECK (occurrence_count >= 1),
    occurrence_ids_json  TEXT NOT NULL,                  -- opaque occ_ IDs only
    synthetic_occurrence_count INTEGER NOT NULL DEFAULT 0 CHECK (synthetic_occurrence_count >= 0),
    method               TEXT NOT NULL,
    grouping_version     TEXT NOT NULL,
    confidence_json      TEXT NOT NULL DEFAULT '{}',     -- similarities and codes only
    triggered            INTEGER NOT NULL CHECK (triggered IN (0,1)),
    PRIMARY KEY (analysis_id, group_id),
    CHECK ((triggered = 1) = (occurrence_count >= 5)),
    CHECK (synthetic_occurrence_count <= occurrence_count)
);
CREATE INDEX idx_question_groups_week ON question_group_results (iso_week, triggered);

CREATE TRIGGER trg_question_analysis_append_only
BEFORE UPDATE ON question_frequency_analyses
BEGIN
    SELECT RAISE(ABORT, 'frequency analyses are append-only');
END;
CREATE TRIGGER trg_question_group_append_only
BEFORE UPDATE ON question_group_results
BEGIN
    SELECT RAISE(ABORT, 'frequency groups are append-only');
END;

-- ================================================================ weekly run identity (questions)
ALTER TABLE weekly_runs ADD COLUMN question_dataset_revision TEXT
    CHECK (question_dataset_revision IS NULL OR length(question_dataset_revision) = 64);
ALTER TABLE weekly_runs ADD COLUMN question_grouping_version TEXT;
ALTER TABLE weekly_runs ADD COLUMN include_synthetic_questions INTEGER NOT NULL DEFAULT 0
    CHECK (include_synthetic_questions IN (0,1));
ALTER TABLE weekly_runs ADD COLUMN question_analysis_id TEXT
    REFERENCES question_frequency_analyses(analysis_id) ON DELETE RESTRICT;

CREATE TRIGGER trg_weekly_run_question_identity_immutable
BEFORE UPDATE OF question_dataset_revision, question_grouping_version, include_synthetic_questions
ON weekly_runs
BEGIN
    SELECT RAISE(ABORT, 'weekly run identity is immutable');
END;
-- The analysis link is written once, with the terminal artefacts.
CREATE TRIGGER trg_weekly_run_question_analysis_once
BEFORE UPDATE OF question_analysis_id ON weekly_runs
WHEN OLD.question_analysis_id IS NOT NULL AND NEW.question_analysis_id IS NOT OLD.question_analysis_id
BEGIN
    SELECT RAISE(ABORT, 'weekly run identity is immutable');
END;

-- ================================================================ explainer origin and topics
ALTER TABLE canonical_explainers ADD COLUMN origin TEXT
    CHECK (origin IS NULL OR origin IN ('review_confusion','recurring_questions','both'));
ALTER TABLE canonical_explainers ADD COLUMN question_group_ids_json TEXT NOT NULL DEFAULT '[]';

CREATE TRIGGER trg_explainer_origin_immutable
BEFORE UPDATE OF origin, question_group_ids_json ON canonical_explainers
BEGIN
    SELECT RAISE(ABORT, 'explainer revisions are append-only');
END;

-- Every explainer topic a run attempted, in priority order: a blocked top topic stays recorded
-- next to any separately identified explainer produced for another qualifying topic.
CREATE TABLE weekly_explainer_topics (
    run_id               TEXT NOT NULL REFERENCES weekly_runs(run_id) ON DELETE CASCADE,
    position             INTEGER NOT NULL CHECK (position >= 1),
    outcome              TEXT NOT NULL CHECK (outcome IN ('completed','blocked')),
    topic_key            TEXT NOT NULL,
    origin               TEXT NOT NULL CHECK (origin IN ('review_confusion','recurring_questions','both')),
    confusion_id         TEXT REFERENCES weekly_confusions(confusion_id) ON DELETE SET NULL,
    question_group_ids_json TEXT NOT NULL DEFAULT '[]',
    explainer_id         TEXT,
    explainer_revision   INTEGER,
    reason_codes         TEXT NOT NULL DEFAULT '',
    available_source_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at           TEXT NOT NULL,
    PRIMARY KEY (run_id, position),
    CHECK ((outcome = 'completed') = (explainer_id IS NOT NULL AND explainer_revision IS NOT NULL)),
    FOREIGN KEY (explainer_id, explainer_revision)
        REFERENCES canonical_explainers(explainer_id, revision) ON DELETE RESTRICT
);

-- ================================================================ canonical reuse log
-- One row per canonical lookup made while answering an investor question (accepted or the safe
-- rejection reason). IDs and codes only.
CREATE TABLE canonical_reuse_log (
    reuse_id             TEXT PRIMARY KEY,
    question_id          TEXT NOT NULL REFERENCES investor_questions(question_id) ON DELETE RESTRICT,
    processing_run_id    TEXT,
    topic_key            TEXT NOT NULL,
    explainer_id         TEXT,
    explainer_revision   INTEGER,
    decision             TEXT NOT NULL CHECK (decision IN ('accepted','rejected','no_candidate')),
    reason_code          TEXT NOT NULL,
    cited_source_id      TEXT,
    cited_source_revision INTEGER,
    fresh_retrievals     INTEGER NOT NULL DEFAULT 0 CHECK (fresh_retrievals >= 0),
    reviewer_verdict     TEXT,
    created_at           TEXT NOT NULL,
    CHECK (decision <> 'accepted' OR (explainer_id IS NOT NULL AND cited_source_id IS NOT NULL))
);
CREATE INDEX idx_canonical_reuse_explainer ON canonical_reuse_log (explainer_id, explainer_revision);

CREATE TRIGGER trg_canonical_reuse_append_only
BEFORE UPDATE ON canonical_reuse_log
BEGIN
    SELECT RAISE(ABORT, 'canonical reuse log is append-only');
END;
