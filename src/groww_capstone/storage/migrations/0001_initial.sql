-- Schema v1 — Groww Agentic Capstone (Phase 2).
-- All timestamps are UTC ISO-8601 strings ending in 'Z'. Dates (review_date, window_*) are IST
-- calendar dates. Free text columns hold privacy-sanitized text only; repositories re-scan on write.
-- Tables for later phases are defined here; their workflows are NOT implemented yet.

-- ================================================================ official sources
CREATE TABLE sources (
    source_id            TEXT PRIMARY KEY CHECK (length(source_id) BETWEEN 1 AND 64),
    title                TEXT NOT NULL,
    publisher            TEXT NOT NULL,
    official_url         TEXT NOT NULL UNIQUE CHECK (official_url LIKE 'https://%'),
    category             TEXT NOT NULL CHECK (category IN (
                            'scheme_information_document','key_information_memorandum','factsheet',
                            'scheme_page','regulator_guidance','investor_education','platform_help')),
    scheme_name          TEXT,
    verification_status  TEXT NOT NULL DEFAULT 'unverified'
                         CHECK (verification_status IN ('unverified','verified','stale','failed')),
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE source_revisions (
    source_revision_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id            TEXT NOT NULL REFERENCES sources(source_id) ON DELETE RESTRICT,
    revision             INTEGER NOT NULL CHECK (revision >= 1),
    content_sha256       TEXT NOT NULL CHECK (length(content_sha256) = 64),
    last_checked_at      TEXT NOT NULL,
    snapshot_relpath     TEXT,
    created_at           TEXT NOT NULL,
    UNIQUE (source_id, revision),
    UNIQUE (source_id, content_sha256)
);

-- ================================================================ reviews (sanitized only)
CREATE TABLE review_imports (
    import_id            TEXT PRIMARY KEY,
    dataset_kind         TEXT NOT NULL CHECK (dataset_kind IN ('historical','live')),
    source_label         TEXT NOT NULL,
    file_sha256          TEXT NOT NULL CHECK (length(file_sha256) = 64),
    privacy_rules_version TEXT NOT NULL,
    summary_json         TEXT NOT NULL,   -- ReviewImportResult: counts and reason codes only
    created_at           TEXT NOT NULL
);

CREATE TABLE reviews (
    review_id            TEXT PRIMARY KEY,
    import_id            TEXT NOT NULL REFERENCES review_imports(import_id) ON DELETE RESTRICT,
    external_review_id   TEXT NOT NULL UNIQUE,
    dataset_kind         TEXT NOT NULL CHECK (dataset_kind IN ('historical','live')),
    text_sanitized       TEXT NOT NULL CHECK (length(text_sanitized) > 0),
    text_sha256          TEXT NOT NULL UNIQUE CHECK (length(text_sha256) = 64),
    rating               INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    review_date          TEXT NOT NULL,   -- IST calendar date YYYY-MM-DD
    iso_week             TEXT NOT NULL,
    was_redacted         INTEGER NOT NULL CHECK (was_redacted IN (0,1)),
    redaction_counts_json TEXT NOT NULL DEFAULT '{}',
    quote_eligible       INTEGER NOT NULL CHECK (quote_eligible IN (0,1)),
    word_count           INTEGER NOT NULL CHECK (word_count > 0),
    created_at           TEXT NOT NULL,
    CHECK (NOT (was_redacted = 1 AND quote_eligible = 1))
);
CREATE INDEX idx_reviews_date ON reviews (dataset_kind, review_date);
CREATE INDEX idx_reviews_week ON reviews (dataset_kind, iso_week);

-- ================================================================ weekly loop
CREATE TABLE weekly_runs (
    run_id               TEXT PRIMARY KEY,
    mode                 TEXT NOT NULL CHECK (mode IN ('historical','live')),
    iso_week             TEXT NOT NULL,
    window_start         TEXT NOT NULL,
    window_end           TEXT NOT NULL,
    as_of_date           TEXT NOT NULL,
    status               TEXT NOT NULL CHECK (status IN (
                            'created','insufficient_data','blocked','awaiting_approval',
                            'completed','failed')),
    review_count         INTEGER NOT NULL CHECK (review_count >= 0),
    period_label         TEXT NOT NULL,
    insufficient_reason  TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    CHECK (window_end >= window_start),
    CHECK (mode <> 'historical' OR period_label LIKE 'Historical dataset%')
);
CREATE INDEX idx_weekly_runs_week ON weekly_runs (mode, iso_week);

CREATE TABLE themes (
    theme_id             TEXT PRIMARY KEY,
    run_id               TEXT NOT NULL REFERENCES weekly_runs(run_id) ON DELETE CASCADE,
    rank                 INTEGER NOT NULL CHECK (rank BETWEEN 1 AND 5),
    label                TEXT NOT NULL,
    description          TEXT NOT NULL DEFAULT '',
    is_confusion         INTEGER NOT NULL DEFAULT 0 CHECK (is_confusion IN (0,1)),
    created_at           TEXT NOT NULL,
    UNIQUE (run_id, rank)
);

CREATE TABLE theme_reviews (
    theme_id             TEXT NOT NULL REFERENCES themes(theme_id) ON DELETE CASCADE,
    review_id            TEXT NOT NULL REFERENCES reviews(review_id) ON DELETE RESTRICT,
    PRIMARY KEY (theme_id, review_id)
);

CREATE TABLE weekly_pulses (
    pulse_id             TEXT PRIMARY KEY,
    run_id               TEXT NOT NULL REFERENCES weekly_runs(run_id) ON DELETE RESTRICT,
    revision             INTEGER NOT NULL CHECK (revision >= 1),
    status               TEXT NOT NULL CHECK (status IN (
                            'draft','in_review','content_approved','rejected','superseded')),
    author               TEXT NOT NULL CHECK (author IN ('agent','human')),
    body_markdown        TEXT NOT NULL,
    word_count           INTEGER NOT NULL CHECK (word_count BETWEEN 1 AND 250),
    content_sha256       TEXT NOT NULL CHECK (length(content_sha256) = 64),
    created_at           TEXT NOT NULL,
    UNIQUE (run_id, revision)
);

CREATE TABLE pulse_quotes (
    pulse_id             TEXT NOT NULL REFERENCES weekly_pulses(pulse_id) ON DELETE CASCADE,
    position             INTEGER NOT NULL CHECK (position BETWEEN 1 AND 3),
    review_id            TEXT NOT NULL REFERENCES reviews(review_id) ON DELETE RESTRICT,
    quote_text           TEXT NOT NULL,
    PRIMARY KEY (pulse_id, position),
    UNIQUE (pulse_id, review_id)
);

CREATE TABLE pulse_action_ideas (
    pulse_id             TEXT NOT NULL REFERENCES weekly_pulses(pulse_id) ON DELETE CASCADE,
    position             INTEGER NOT NULL CHECK (position BETWEEN 1 AND 3),
    theme_id             TEXT NOT NULL REFERENCES themes(theme_id) ON DELETE RESTRICT,
    idea_text            TEXT NOT NULL,
    PRIMARY KEY (pulse_id, position)
);

-- ================================================================ investor loop
CREATE TABLE question_frequency_groups (
    group_id             TEXT PRIMARY KEY,
    iso_week             TEXT NOT NULL,
    canonical_question   TEXT NOT NULL,
    scheme_name          TEXT,
    intent               TEXT NOT NULL,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
CREATE INDEX idx_qfg_week ON question_frequency_groups (iso_week);

CREATE TABLE investor_questions (
    question_id          TEXT PRIMARY KEY,
    text_sanitized       TEXT NOT NULL CHECK (length(text_sanitized) > 0),
    origin               TEXT NOT NULL CHECK (origin IN ('synthetic_fixture','user_submitted','imported')),
    status               TEXT NOT NULL CHECK (status IN (
                            'received','classified','drafted','refused','insufficient_evidence','closed')),
    intent               TEXT,
    scheme_name          TEXT,
    was_redacted         INTEGER NOT NULL CHECK (was_redacted IN (0,1)),
    redaction_counts_json TEXT NOT NULL DEFAULT '{}',
    received_at          TEXT NOT NULL,
    iso_week             TEXT NOT NULL,
    frequency_group_id   TEXT REFERENCES question_frequency_groups(group_id) ON DELETE SET NULL,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
CREATE INDEX idx_questions_week ON investor_questions (iso_week);
CREATE INDEX idx_questions_status ON investor_questions (status);

CREATE TABLE reply_drafts (
    draft_id             TEXT PRIMARY KEY,
    question_id          TEXT NOT NULL REFERENCES investor_questions(question_id) ON DELETE RESTRICT,
    kind                 TEXT NOT NULL CHECK (kind IN ('factual','refusal','insufficient_evidence')),
    status               TEXT NOT NULL CHECK (status IN (
                            'draft','in_review','content_approved','rejected','superseded')),
    current_revision     INTEGER NOT NULL CHECK (current_revision >= 1),
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE reply_draft_revisions (
    draft_id             TEXT NOT NULL REFERENCES reply_drafts(draft_id) ON DELETE CASCADE,
    revision             INTEGER NOT NULL CHECK (revision >= 1),
    author               TEXT NOT NULL CHECK (author IN ('agent','human')),
    body                 TEXT NOT NULL,
    citation_source_id   TEXT REFERENCES sources(source_id) ON DELETE RESTRICT,
    citation_source_revision INTEGER,
    sources_last_updated TEXT,
    routing_note         TEXT NOT NULL DEFAULT '',
    content_sha256       TEXT NOT NULL CHECK (length(content_sha256) = 64),
    created_at           TEXT NOT NULL,
    PRIMARY KEY (draft_id, revision)
);

CREATE TABLE reviewer_findings (
    finding_id           TEXT PRIMARY KEY,
    draft_id             TEXT NOT NULL,
    revision             INTEGER NOT NULL,
    check_name           TEXT NOT NULL,
    passed               INTEGER NOT NULL CHECK (passed IN (0,1)),
    severity             TEXT NOT NULL CHECK (severity IN ('blocking','warning')),
    detail_code          TEXT NOT NULL,
    created_at           TEXT NOT NULL,
    FOREIGN KEY (draft_id, revision) REFERENCES reply_draft_revisions(draft_id, revision)
        ON DELETE CASCADE
);

-- ================================================================ canonical explainers
CREATE TABLE canonical_explainers (
    explainer_id         TEXT NOT NULL,
    revision             INTEGER NOT NULL CHECK (revision >= 1),
    topic_key            TEXT NOT NULL,
    scheme_name          TEXT,
    status               TEXT NOT NULL CHECK (status IN (
                            'draft','in_review','approved','rejected','stale','superseded')),
    bullets_json         TEXT NOT NULL,
    bullet_count         INTEGER NOT NULL CHECK (bullet_count BETWEEN 1 AND 6),
    content_sha256       TEXT NOT NULL CHECK (length(content_sha256) = 64),
    approved_at          TEXT,
    created_at           TEXT NOT NULL,
    PRIMARY KEY (explainer_id, revision),
    CHECK ((status = 'approved') = (approved_at IS NOT NULL))
);
CREATE UNIQUE INDEX uq_explainer_one_approved_per_topic
    ON canonical_explainers (topic_key) WHERE status = 'approved';

CREATE TABLE explainer_sources (
    explainer_id         TEXT NOT NULL,
    revision             INTEGER NOT NULL,
    position             INTEGER NOT NULL CHECK (position IN (1,2)),
    source_id            TEXT NOT NULL REFERENCES sources(source_id) ON DELETE RESTRICT,
    source_revision_id   INTEGER NOT NULL REFERENCES source_revisions(source_revision_id),
    PRIMARY KEY (explainer_id, revision, position),
    UNIQUE (explainer_id, revision, source_id),
    FOREIGN KEY (explainer_id, revision) REFERENCES canonical_explainers(explainer_id, revision)
        ON DELETE CASCADE
);

-- ================================================================ approvals and execution
CREATE TABLE approval_records (
    approval_id          TEXT PRIMARY KEY,
    approval_kind        TEXT NOT NULL CHECK (approval_kind IN ('content_approval','action_authorization')),
    action_type          TEXT NOT NULL CHECK (action_type IN (
                            'content_review','google_docs_append','gmail_create_draft')),
    target_type          TEXT NOT NULL CHECK (target_type IN (
                            'weekly_pulse','reply_draft','canonical_explainer')),
    target_id            TEXT NOT NULL,
    content_revision     INTEGER NOT NULL CHECK (content_revision >= 1),
    content_sha256       TEXT NOT NULL CHECK (length(content_sha256) = 64),
    destination_fingerprint TEXT CHECK (destination_fingerprint IS NULL OR length(destination_fingerprint) = 64),
    destination_label    TEXT,
    content_approval_id  TEXT REFERENCES approval_records(approval_id) ON DELETE RESTRICT,
    status               TEXT NOT NULL CHECK (status IN (
                            'pending','approved','rejected','invalidated','consumed')),
    approver_id          TEXT,
    decided_at           TEXT,
    invalidated_at       TEXT,
    invalidation_reason  TEXT,
    created_at           TEXT NOT NULL,
    -- content approval: no destination, action_type content_review, no parent
    CHECK (approval_kind <> 'content_approval' OR (
        action_type = 'content_review' AND destination_fingerprint IS NULL
        AND content_approval_id IS NULL)),
    -- action authorization: external action, exact destination, references a content approval
    CHECK (approval_kind <> 'action_authorization' OR (
        action_type IN ('google_docs_append','gmail_create_draft')
        AND destination_fingerprint IS NOT NULL AND destination_label IS NOT NULL
        AND content_approval_id IS NOT NULL)),
    CHECK (status NOT IN ('approved','rejected','consumed')
           OR (approver_id IS NOT NULL AND decided_at IS NOT NULL)),
    CHECK ((status = 'invalidated') = (invalidated_at IS NOT NULL))
);
CREATE INDEX idx_approvals_target ON approval_records (target_type, target_id, content_revision);
-- At most one live (pending/approved) approval per exact binding.
CREATE UNIQUE INDEX uq_approval_active_binding ON approval_records (
    approval_kind, action_type, target_type, target_id, content_revision,
    COALESCE(destination_fingerprint, '')
) WHERE status IN ('pending','approved');

-- Binding columns are immutable once written.
CREATE TRIGGER trg_approval_binding_immutable
BEFORE UPDATE OF approval_kind, action_type, target_type, target_id, content_revision,
                 content_sha256, destination_fingerprint, destination_label, content_approval_id,
                 approval_id
ON approval_records
BEGIN
    SELECT RAISE(ABORT, 'approval binding is immutable');
END;

-- Terminal states cannot be reopened or changed (re-writing the same terminal status is a no-op,
-- which happens when two invalidation triggers reach the same row).
CREATE TRIGGER trg_approval_terminal
BEFORE UPDATE OF status ON approval_records
WHEN OLD.status IN ('rejected','invalidated','consumed') AND NEW.status <> OLD.status
BEGIN
    SELECT RAISE(ABORT, 'approval is in a terminal state');
END;

-- An action authorization must match its content approval's target, revision and hash, and that
-- content approval must be approved at the time of insertion.
CREATE TRIGGER trg_action_authorization_matches_content
BEFORE INSERT ON approval_records
WHEN NEW.approval_kind = 'action_authorization'
BEGIN
    SELECT RAISE(ABORT, 'action authorization does not match an approved content approval')
    WHERE NOT EXISTS (
        SELECT 1 FROM approval_records c
        WHERE c.approval_id = NEW.content_approval_id
          AND c.approval_kind = 'content_approval'
          AND c.status = 'approved'
          AND c.target_type = NEW.target_type
          AND c.target_id = NEW.target_id
          AND c.content_revision = NEW.content_revision
          AND c.content_sha256 = NEW.content_sha256
    );
END;

-- New content revisions invalidate approvals of older revisions (edit => re-approval).
CREATE TRIGGER trg_reply_revision_invalidates
AFTER INSERT ON reply_draft_revisions
BEGIN
    UPDATE approval_records
       SET status = 'invalidated', invalidated_at = NEW.created_at,
           invalidation_reason = 'new_content_revision'
     WHERE target_type = 'reply_draft' AND target_id = NEW.draft_id
       AND content_revision < NEW.revision AND status IN ('pending','approved');
END;

CREATE TRIGGER trg_pulse_revision_invalidates
AFTER INSERT ON weekly_pulses
BEGIN
    UPDATE approval_records
       SET status = 'invalidated', invalidated_at = NEW.created_at,
           invalidation_reason = 'new_content_revision'
     WHERE target_type = 'weekly_pulse' AND target_id = NEW.run_id
       AND content_revision < NEW.revision AND status IN ('pending','approved');
END;

CREATE TRIGGER trg_explainer_revision_invalidates
AFTER INSERT ON canonical_explainers
BEGIN
    UPDATE approval_records
       SET status = 'invalidated', invalidated_at = NEW.created_at,
           invalidation_reason = 'new_content_revision'
     WHERE target_type = 'canonical_explainer' AND target_id = NEW.explainer_id
       AND content_revision < NEW.revision AND status IN ('pending','approved');
END;

-- Invalidating a content approval cascades to the action authorizations that depend on it.
CREATE TRIGGER trg_content_invalidation_cascades
AFTER UPDATE OF status ON approval_records
WHEN NEW.approval_kind = 'content_approval' AND NEW.status IN ('invalidated','rejected')
BEGIN
    UPDATE approval_records
       SET status = 'invalidated', invalidated_at = COALESCE(NEW.invalidated_at, NEW.decided_at),
           invalidation_reason = 'content_approval_withdrawn'
     WHERE content_approval_id = NEW.approval_id AND status IN ('pending','approved');
END;

CREATE TABLE execution_ledger (
    execution_id         TEXT PRIMARY KEY,
    approval_id          TEXT NOT NULL UNIQUE REFERENCES approval_records(approval_id) ON DELETE RESTRICT,
    action_type          TEXT NOT NULL CHECK (action_type IN ('google_docs_append','gmail_create_draft')),
    mode                 TEXT NOT NULL CHECK (mode IN ('dry_run','live')),
    status               TEXT NOT NULL CHECK (status IN (
                            'reserved','succeeded','failed','unknown','dry_run_recorded')),
    external_ref         TEXT,
    error_code           TEXT,
    created_at           TEXT NOT NULL,
    completed_at         TEXT,
    CHECK (mode <> 'dry_run' OR status IN ('reserved','dry_run_recorded'))
);

-- Only an approved action authorization can be reserved for execution.
CREATE TRIGGER trg_execution_requires_authorization
BEFORE INSERT ON execution_ledger
BEGIN
    SELECT RAISE(ABORT, 'execution requires an approved action authorization')
    WHERE NOT EXISTS (
        SELECT 1 FROM approval_records a
        WHERE a.approval_id = NEW.approval_id
          AND a.approval_kind = 'action_authorization'
          AND a.status = 'approved'
          AND a.action_type = NEW.action_type
    );
END;
