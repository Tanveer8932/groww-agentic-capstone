-- migration-option: foreign_keys_off
-- Schema v3 — Phase 4: investor question queue, persisted reply drafts, independent reviewer
-- results, processing runs, supplemental-source provenance, and a data-remediation audit.
--
-- investor_questions and reply_drafts are rebuilt (SQLite cannot alter CHECK constraints) with the
-- documented 12-step procedure: the runner disables foreign keys for this migration only, the
-- rebuild runs in one transaction, and the runner then requires PRAGMA foreign_key_check to be
-- clean and re-enables foreign keys. Migrations 0001 and 0002 are never edited.

-- ================================================================ sources: supplemental provenance
ALTER TABLE sources ADD COLUMN linked_from_source_id TEXT REFERENCES sources(source_id);

-- ================================================================ investor_questions (rebuilt)
CREATE TABLE investor_questions_v3 (
    question_id          TEXT PRIMARY KEY,
    occurrence_id        TEXT NOT NULL UNIQUE,      -- one genuine occurrence (weekly counting)
    submission_key       TEXT UNIQUE,               -- opaque idempotency key; NULL = none given
    text_sanitized       TEXT NOT NULL CHECK (length(text_sanitized) BETWEEN 1 AND 2000),
    text_sha256          TEXT CHECK (text_sha256 IS NULL OR length(text_sha256) = 64),
    origin               TEXT NOT NULL CHECK (origin IN ('synthetic_fixture','user_submitted','imported')),
    status               TEXT NOT NULL CHECK (status IN (
                            'pending','processing','awaiting_human_review','approved','rejected',
                            'failed')),
    terminal_outcome     TEXT CHECK (terminal_outcome IS NULL OR terminal_outcome IN (
                            'factual','refusal','clarification','insufficient_evidence')),
    intent               TEXT,
    scheme_name          TEXT,
    scheme_id            TEXT,
    plan_type            TEXT CHECK (plan_type IS NULL OR plan_type IN ('direct','regular')),
    topic                TEXT,
    factual_intent       TEXT,                      -- normalized facet, e.g. minimum_investment.sip
    frequency_eligible   INTEGER NOT NULL DEFAULT 0 CHECK (frequency_eligible IN (0,1)),
    was_redacted         INTEGER NOT NULL CHECK (was_redacted IN (0,1)),
    redaction_counts_json TEXT NOT NULL DEFAULT '{}',
    received_at          TEXT NOT NULL,
    iso_week             TEXT NOT NULL,             -- Asia/Kolkata ISO week of received_at
    frequency_group_id   TEXT REFERENCES question_frequency_groups(group_id) ON DELETE SET NULL,
    attempt_count        INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    lease_owner          TEXT,
    lease_expires_at     TEXT,
    last_error_code      TEXT,
    completed_at         TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    CHECK ((status = 'processing') = (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)),
    CHECK (status NOT IN ('awaiting_human_review','approved','rejected')
           OR terminal_outcome IS NOT NULL),
    CHECK (frequency_eligible = 0 OR status IN ('awaiting_human_review','approved','rejected'))
);

-- Legacy (Phase 2) rows, if any: received/classified -> pending; drafted/refused/
-- insufficient_evidence -> awaiting_human_review with the matching outcome; closed -> failed.
INSERT INTO investor_questions_v3 (
    question_id, occurrence_id, submission_key, text_sanitized, text_sha256, origin, status,
    terminal_outcome, intent, scheme_name, was_redacted, redaction_counts_json, received_at,
    iso_week, frequency_group_id, created_at, updated_at)
SELECT question_id, 'occ_' || substr(question_id, instr(question_id, '_') + 1), NULL,
       text_sanitized, NULL, origin,
       CASE status WHEN 'received' THEN 'pending' WHEN 'classified' THEN 'pending'
                   WHEN 'closed' THEN 'failed' ELSE 'awaiting_human_review' END,
       CASE status WHEN 'drafted' THEN 'factual' WHEN 'refused' THEN 'refusal'
                   WHEN 'insufficient_evidence' THEN 'insufficient_evidence' ELSE NULL END,
       intent, scheme_name, was_redacted, redaction_counts_json, received_at, iso_week,
       frequency_group_id, created_at, updated_at
  FROM investor_questions;
DROP TABLE investor_questions;
ALTER TABLE investor_questions_v3 RENAME TO investor_questions;
CREATE INDEX idx_questions_week ON investor_questions (iso_week);
CREATE INDEX idx_questions_status ON investor_questions (status, received_at);
CREATE INDEX idx_questions_lease ON investor_questions (status, lease_expires_at);
CREATE INDEX idx_questions_frequency ON investor_questions (iso_week, frequency_eligible);

-- What was asked, when, and by which origin never changes after intake.
CREATE TRIGGER trg_question_identity_immutable
BEFORE UPDATE OF question_id, occurrence_id, submission_key, text_sanitized, text_sha256, origin,
                 received_at, iso_week, was_redacted, redaction_counts_json
ON investor_questions
BEGIN
    SELECT RAISE(ABORT, 'question record is immutable');
END;

-- A human decision on a question is final (Phase 7 records it; nothing may overwrite it).
CREATE TRIGGER trg_question_decision_final
BEFORE UPDATE ON investor_questions
WHEN OLD.status IN ('approved','rejected')
BEGIN
    SELECT RAISE(ABORT, 'question decision is final');
END;

-- ================================================================ reply_drafts (rebuilt)
CREATE TABLE reply_drafts_v3 (
    draft_id             TEXT PRIMARY KEY,
    question_id          TEXT NOT NULL UNIQUE REFERENCES investor_questions(question_id)
                              ON DELETE RESTRICT,   -- one agent draft per question occurrence
    kind                 TEXT NOT NULL CHECK (kind IN (
                            'factual','refusal','clarification','insufficient_evidence')),
    status               TEXT NOT NULL CHECK (status IN (
                            'draft','in_review','content_approved','rejected','superseded')),
    current_revision     INTEGER NOT NULL CHECK (current_revision >= 1),
    processing_run_id    TEXT,
    reviewer_verdict     TEXT CHECK (reviewer_verdict IS NULL OR reviewer_verdict IN (
                            'pass','revise','refuse','insufficient_evidence',
                            'clarification_required')),
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
INSERT INTO reply_drafts_v3 (draft_id, question_id, kind, status, current_revision, created_at,
                             updated_at)
SELECT draft_id, question_id, kind, status, current_revision, created_at, updated_at
  FROM reply_drafts;
DROP TABLE reply_drafts;
ALTER TABLE reply_drafts_v3 RENAME TO reply_drafts;

-- Approved or rejected drafts are history: only a move to 'superseded' is allowed, nothing else.
CREATE TRIGGER trg_reply_draft_decision_final
BEFORE UPDATE ON reply_drafts
WHEN OLD.status IN ('content_approved','rejected')
 AND (NEW.status <> 'superseded' OR NEW.current_revision <> OLD.current_revision
      OR NEW.kind <> OLD.kind OR NEW.question_id <> OLD.question_id)
BEGIN
    SELECT RAISE(ABORT, 'reply draft decision is final');
END;

-- ================================================================ draft revisions: metadata
ALTER TABLE reply_draft_revisions ADD COLUMN topic TEXT;
ALTER TABLE reply_draft_revisions ADD COLUMN scheme_id TEXT;
ALTER TABLE reply_draft_revisions ADD COLUMN plan_type TEXT
    CHECK (plan_type IS NULL OR plan_type IN ('direct','regular'));
ALTER TABLE reply_draft_revisions ADD COLUMN effective_date TEXT;
ALTER TABLE reply_draft_revisions ADD COLUMN educational_source_id TEXT
    REFERENCES sources(source_id) ON DELETE RESTRICT;
ALTER TABLE reply_draft_revisions ADD COLUMN educational_source_revision INTEGER;
ALTER TABLE reply_draft_revisions ADD COLUMN documents_attempted_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE reply_draft_revisions ADD COLUMN clarification_options_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE reply_draft_revisions ADD COLUMN reason_code TEXT;
ALTER TABLE reply_draft_revisions ADD COLUMN retrieval_attempts INTEGER
    CHECK (retrieval_attempts IS NULL OR retrieval_attempts BETWEEN 0 AND 4);
ALTER TABLE reply_draft_revisions ADD COLUMN reviewer_revisions INTEGER
    CHECK (reviewer_revisions IS NULL OR reviewer_revisions BETWEEN 0 AND 1);
ALTER TABLE reply_draft_revisions ADD COLUMN generation TEXT;

-- Revisions are append-only: an edit is a new revision, never an update or a delete.
CREATE TRIGGER trg_reply_revision_append_only
BEFORE UPDATE ON reply_draft_revisions
BEGIN
    SELECT RAISE(ABORT, 'draft revisions are append-only');
END;

-- Claim-level evidence: which chunk span of which source revision supports each sentence.
CREATE TABLE draft_claim_evidence (
    draft_id             TEXT NOT NULL,
    revision             INTEGER NOT NULL,
    position             INTEGER NOT NULL CHECK (position BETWEEN 1 AND 3),
    sentence_index       INTEGER NOT NULL CHECK (sentence_index BETWEEN 0 AND 2),
    chunk_id             TEXT NOT NULL,
    source_id            TEXT NOT NULL REFERENCES sources(source_id) ON DELETE RESTRICT,
    source_revision      INTEGER NOT NULL CHECK (source_revision >= 1),
    start_offset         INTEGER NOT NULL CHECK (start_offset >= 0),
    end_offset           INTEGER NOT NULL CHECK (end_offset >= start_offset),
    PRIMARY KEY (draft_id, revision, position),
    FOREIGN KEY (draft_id, revision) REFERENCES reply_draft_revisions(draft_id, revision)
        ON DELETE CASCADE
);

-- ================================================================ independent reviewer results
ALTER TABLE reviewer_findings ADD COLUMN review_round INTEGER NOT NULL DEFAULT 1
    CHECK (review_round BETWEEN 1 AND 3);

CREATE TABLE reviewer_results (
    draft_id             TEXT NOT NULL,
    revision             INTEGER NOT NULL,
    review_round         INTEGER NOT NULL CHECK (review_round BETWEEN 1 AND 3),
    verdict              TEXT NOT NULL CHECK (verdict IN (
                            'pass','revise','refuse','insufficient_evidence',
                            'clarification_required')),
    grounding_status     TEXT NOT NULL CHECK (grounding_status IN ('pass','fail','not_applicable')),
    responsiveness_status TEXT NOT NULL CHECK (responsiveness_status IN ('pass','fail','not_applicable')),
    citation_status      TEXT NOT NULL CHECK (citation_status IN ('pass','fail','not_applicable')),
    compliance_status    TEXT NOT NULL CHECK (compliance_status IN ('pass','fail','not_applicable')),
    privacy_status       TEXT NOT NULL CHECK (privacy_status IN ('pass','fail','not_applicable')),
    remediation_json     TEXT NOT NULL DEFAULT '[]',
    evidence_refs_json   TEXT NOT NULL DEFAULT '[]',
    llm_opinion          TEXT NOT NULL DEFAULT 'not_used'
                         CHECK (llm_opinion IN ('not_used','agree','concern','unavailable')),
    reviewer_version     TEXT NOT NULL,
    created_at           TEXT NOT NULL,
    PRIMARY KEY (draft_id, revision, review_round),
    FOREIGN KEY (draft_id, revision) REFERENCES reply_draft_revisions(draft_id, revision)
        ON DELETE CASCADE
);

-- ================================================================ processing runs (safe trace)
CREATE TABLE question_processing_runs (
    run_id               TEXT PRIMARY KEY,
    question_id          TEXT NOT NULL REFERENCES investor_questions(question_id) ON DELETE RESTRICT,
    attempt              INTEGER NOT NULL CHECK (attempt >= 1),
    worker_id            TEXT NOT NULL,
    started_at           TEXT NOT NULL,
    finished_at          TEXT,
    outcome              TEXT CHECK (outcome IS NULL OR outcome IN (
                            'completed','failed','abandoned','lease_lost')),
    terminal_outcome     TEXT,
    error_code           TEXT,
    retrieval_attempts   INTEGER NOT NULL DEFAULT 0 CHECK (retrieval_attempts BETWEEN 0 AND 4),
    reviewer_revisions   INTEGER NOT NULL DEFAULT 0 CHECK (reviewer_revisions BETWEEN 0 AND 1),
    llm_requests         INTEGER NOT NULL DEFAULT 0 CHECK (llm_requests >= 0),
    trace_json           TEXT NOT NULL DEFAULT '[]',   -- stages, codes, IDs, scores only
    UNIQUE (question_id, attempt)
);
CREATE INDEX idx_processing_runs_question ON question_processing_runs (question_id, attempt);

-- ================================================================ data remediation audit
CREATE TABLE data_remediations (
    remediation_id       TEXT PRIMARY KEY,
    kind                 TEXT NOT NULL,
    target_table         TEXT NOT NULL,
    target_id            TEXT NOT NULL,                -- opaque internal ID only
    reason_code          TEXT NOT NULL,
    rules_version        TEXT NOT NULL,
    applied_at           TEXT NOT NULL,
    UNIQUE (kind, target_table, target_id)
);
