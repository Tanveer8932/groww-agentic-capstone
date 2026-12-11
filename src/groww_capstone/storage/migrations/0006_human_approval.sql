-- Schema v6 — Phase 7: production human approval, operator authentication, revision-edit audit,
-- external action authorization binding (payload + package manifest), and the external execution
-- ledger with its full state machine.
--
-- Additive only (no table rebuild, foreign keys stay on). No existing row is modified. Migrations
-- 0001-0005 are never edited. The Phase 2 `execution_ledger` table is kept unchanged (legacy, unused
-- by Phase 7; it had no rows); Phase 7 executions live in `external_executions`.

-- ================================================================ operator authentication
-- Server-side operator sessions. Only the SHA-256 of the opaque session token is stored.
CREATE TABLE operator_sessions (
    session_id           TEXT PRIMARY KEY,
    token_sha256         TEXT NOT NULL UNIQUE CHECK (length(token_sha256) = 64),
    operator_id          TEXT NOT NULL CHECK (length(operator_id) BETWEEN 1 AND 64),
    operator_kind        TEXT NOT NULL CHECK (operator_kind IN ('operator','test_operator')),
    auth_method          TEXT NOT NULL CHECK (auth_method IN ('password_pbkdf2','test_credential')),
    created_at           TEXT NOT NULL,
    expires_at           TEXT NOT NULL,
    revoked_at           TEXT,
    CHECK (expires_at > created_at)
);
CREATE INDEX idx_operator_sessions_operator ON operator_sessions (operator_id, created_at);

CREATE TRIGGER trg_operator_session_immutable
BEFORE UPDATE OF session_id, token_sha256, operator_id, operator_kind, auth_method, created_at,
                 expires_at
ON operator_sessions
BEGIN
    SELECT RAISE(ABORT, 'operator session is immutable');
END;

-- Login attempts (for lockout); operator IDs are configured usernames, never investor data.
CREATE TABLE operator_auth_events (
    event_id             TEXT PRIMARY KEY,
    operator_id          TEXT NOT NULL CHECK (length(operator_id) BETWEEN 1 AND 64),
    outcome              TEXT NOT NULL CHECK (outcome IN (
                            'login_succeeded','login_failed','locked_out','logout')),
    created_at           TEXT NOT NULL
);
CREATE INDEX idx_operator_auth_events ON operator_auth_events (operator_id, created_at);
CREATE TRIGGER trg_operator_auth_events_append_only
BEFORE UPDATE ON operator_auth_events
BEGIN
    SELECT RAISE(ABORT, 'operator auth events are append-only');
END;

-- ================================================================ approval binding extensions
-- payload_sha256: SHA-256 of the exact rendered MCP tool arguments (action authorizations only).
-- package_manifest_json: every artefact revision + hash included in a delivered package.
-- expires_at: approval requests and action authorizations expire.
-- decided_via: written only by the approval service; canonical reuse requires it in production.
-- approver_kind: operator | test_operator | isolated_fixture (Phase 6 fixtures stay NULL).
ALTER TABLE approval_records ADD COLUMN payload_sha256 TEXT
    CHECK (payload_sha256 IS NULL OR length(payload_sha256) = 64);
ALTER TABLE approval_records ADD COLUMN package_manifest_json TEXT;
ALTER TABLE approval_records ADD COLUMN expires_at TEXT;
ALTER TABLE approval_records ADD COLUMN decided_via TEXT;
ALTER TABLE approval_records ADD COLUMN approver_kind TEXT
    CHECK (approver_kind IS NULL OR approver_kind IN ('operator','test_operator','isolated_fixture'));
ALTER TABLE approval_records ADD COLUMN decision_session_id TEXT;
ALTER TABLE approval_records ADD COLUMN requested_by TEXT;
-- Code-owned reason for a rejection (e.g. inaccurate, off_policy); never free text.
ALTER TABLE approval_records ADD COLUMN decision_reason TEXT;

CREATE TRIGGER trg_approval_binding_v6_immutable
BEFORE UPDATE OF payload_sha256, package_manifest_json, expires_at, requested_by
ON approval_records
BEGIN
    SELECT RAISE(ABORT, 'approval binding is immutable');
END;

-- A decision is written once: approver identity, channel and session cannot be rewritten.
CREATE TRIGGER trg_approval_decision_once
BEFORE UPDATE OF approver_id, decided_at, decided_via, approver_kind, decision_session_id,
                 decision_reason
ON approval_records
WHEN OLD.decided_at IS NOT NULL
 AND (NEW.approver_id IS NOT OLD.approver_id OR NEW.decided_at IS NOT OLD.decided_at
      OR NEW.decided_via IS NOT OLD.decided_via OR NEW.approver_kind IS NOT OLD.approver_kind
      OR NEW.decision_session_id IS NOT OLD.decision_session_id
      OR NEW.decision_reason IS NOT OLD.decision_reason)
BEGIN
    SELECT RAISE(ABORT, 'approval binding is immutable');
END;

-- ================================================================ revision edit audit
-- One row per human edit that produced a new revision. Hashes, codes and IDs only (the content
-- itself lives in the append-only revision tables).
CREATE TABLE revision_edits (
    edit_id              TEXT PRIMARY KEY,
    target_type          TEXT NOT NULL CHECK (target_type IN (
                            'weekly_pulse','reply_draft','canonical_explainer')),
    target_id            TEXT NOT NULL,
    from_revision        INTEGER NOT NULL CHECK (from_revision >= 1),
    to_revision          INTEGER NOT NULL CHECK (to_revision = from_revision + 1),
    before_sha256        TEXT NOT NULL CHECK (length(before_sha256) = 64),
    after_sha256         TEXT NOT NULL CHECK (length(after_sha256) = 64),
    editor_id            TEXT NOT NULL,
    editor_kind          TEXT NOT NULL CHECK (editor_kind IN ('operator','test_operator')),
    session_id           TEXT,
    validation_codes     TEXT NOT NULL DEFAULT '',
    invalidated_approvals INTEGER NOT NULL DEFAULT 0 CHECK (invalidated_approvals >= 0),
    created_at           TEXT NOT NULL,
    UNIQUE (target_type, target_id, to_revision),
    CHECK (before_sha256 <> after_sha256)
);
CREATE INDEX idx_revision_edits_target ON revision_edits (target_type, target_id, to_revision);
CREATE TRIGGER trg_revision_edits_append_only
BEFORE UPDATE ON revision_edits
BEGIN
    SELECT RAISE(ABORT, 'revision edits are append-only');
END;
CREATE TRIGGER trg_revision_edits_no_delete
BEFORE DELETE ON revision_edits
BEGIN
    SELECT RAISE(ABORT, 'revision edits are append-only');
END;

-- Pulse revisions record who authored a human revision (NULL for agent revisions).
ALTER TABLE weekly_pulses ADD COLUMN edited_by TEXT;
-- Explainer revisions: author of the revision (agent / human).
ALTER TABLE canonical_explainers ADD COLUMN author TEXT NOT NULL DEFAULT 'agent'
    CHECK (author IN ('agent','human'));

-- ================================================================ external execution ledger
-- States: reserved -> executing -> succeeded | failed | outcome_unknown; reserved -> failed
-- (refused before dispatch) | cancelled; dry runs: reserved -> dry_run_completed | failed.
-- outcome_unknown is resolved only by an operator reconciliation (succeeded or failed).
CREATE TABLE external_executions (
    execution_id         TEXT PRIMARY KEY,
    authorization_id     TEXT NOT NULL REFERENCES approval_records(approval_id) ON DELETE RESTRICT,
    attempt              INTEGER NOT NULL CHECK (attempt >= 1),
    action_type          TEXT NOT NULL CHECK (action_type IN ('google_docs_append','gmail_create_draft')),
    mcp_tool             TEXT NOT NULL CHECK (mcp_tool IN ('google_docs_append_content','gmail_create_draft')),
    mode                 TEXT NOT NULL CHECK (mode IN ('dry_run','live')),
    status               TEXT NOT NULL CHECK (status IN (
                            'reserved','executing','succeeded','failed','outcome_unknown',
                            'cancelled','dry_run_completed')),
    target_type          TEXT NOT NULL,
    target_id            TEXT NOT NULL,
    content_revision     INTEGER NOT NULL CHECK (content_revision >= 1),
    content_sha256       TEXT NOT NULL CHECK (length(content_sha256) = 64),
    destination_fingerprint TEXT NOT NULL CHECK (length(destination_fingerprint) = 64),
    payload_sha256       TEXT NOT NULL CHECK (length(payload_sha256) = 64),
    operator_id          TEXT NOT NULL,
    reserved_at          TEXT NOT NULL,
    dispatched_at        TEXT,
    completed_at         TEXT,
    error_code           TEXT,
    external_ref_sha256  TEXT CHECK (external_ref_sha256 IS NULL OR length(external_ref_sha256) = 64),
    response_status      TEXT,
    characters_appended  INTEGER,
    reconciled_by        TEXT,
    reconciled_at        TEXT,
    reconciliation_code  TEXT,
    UNIQUE (authorization_id, mode, attempt),
    CHECK ((action_type = 'google_docs_append') = (mcp_tool = 'google_docs_append_content')),
    CHECK (mode <> 'dry_run' OR status IN ('reserved','dry_run_completed','failed')),
    CHECK (mode <> 'live' OR status <> 'dry_run_completed'),
    CHECK (status NOT IN ('executing','outcome_unknown') OR dispatched_at IS NOT NULL),
    CHECK (status IN ('reserved','executing') OR completed_at IS NOT NULL),
    CHECK ((reconciled_by IS NULL) = (reconciled_at IS NULL))
);
CREATE INDEX idx_external_exec_target ON external_executions (target_type, target_id);
-- At most one live execution per authorization that may have written (or may still write).
-- A definite failure frees the slot for an explicit, operator-initiated new attempt.
CREATE UNIQUE INDEX uq_external_exec_live_once ON external_executions (authorization_id)
    WHERE mode = 'live' AND status IN ('reserved','executing','succeeded','outcome_unknown');

-- A reservation must match an approved, unexpired action authorization exactly.
CREATE TRIGGER trg_external_exec_requires_authorization
BEFORE INSERT ON external_executions
BEGIN
    SELECT RAISE(ABORT, 'execution requires an approved action authorization')
    WHERE NEW.status <> 'reserved' OR NOT EXISTS (
        SELECT 1 FROM approval_records a
        WHERE a.approval_id = NEW.authorization_id
          AND a.approval_kind = 'action_authorization'
          AND a.status = 'approved'
          AND a.action_type = NEW.action_type
          AND a.target_type = NEW.target_type
          AND a.target_id = NEW.target_id
          AND a.content_revision = NEW.content_revision
          AND a.content_sha256 = NEW.content_sha256
          AND a.destination_fingerprint = NEW.destination_fingerprint
          AND a.payload_sha256 = NEW.payload_sha256
          AND (a.expires_at IS NULL OR a.expires_at > NEW.reserved_at)
    );
END;

CREATE TRIGGER trg_external_exec_binding_immutable
BEFORE UPDATE OF execution_id, authorization_id, attempt, action_type, mcp_tool, mode, target_type,
                 target_id, content_revision, content_sha256, destination_fingerprint,
                 payload_sha256, operator_id, reserved_at
ON external_executions
BEGIN
    SELECT RAISE(ABORT, 'execution record is immutable');
END;

-- Allowed status transitions only.
CREATE TRIGGER trg_external_exec_transitions
BEFORE UPDATE OF status ON external_executions
WHEN NEW.status <> OLD.status AND NOT (
       (OLD.status = 'reserved' AND NEW.status IN ('executing','failed','cancelled','dry_run_completed'))
    OR (OLD.status = 'executing' AND NEW.status IN ('succeeded','failed','outcome_unknown'))
    OR (OLD.status = 'outcome_unknown' AND NEW.status IN ('succeeded','failed')
        AND NEW.reconciled_by IS NOT NULL)
)
BEGIN
    SELECT RAISE(ABORT, 'execution status transition is not allowed');
END;

-- Terminal executions are history.
CREATE TRIGGER trg_external_exec_terminal
BEFORE UPDATE ON external_executions
WHEN OLD.status IN ('succeeded','failed','cancelled','dry_run_completed')
BEGIN
    SELECT RAISE(ABORT, 'execution record is immutable');
END;

CREATE TRIGGER trg_external_exec_no_delete
BEFORE DELETE ON external_executions
BEGIN
    SELECT RAISE(ABORT, 'execution record is immutable');
END;
