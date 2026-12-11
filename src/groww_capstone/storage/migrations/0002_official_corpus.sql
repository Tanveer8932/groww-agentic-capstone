-- Schema v2 — Phase 3: official corpus provenance, fetch attempts, and snapshot metadata.
-- Additive only. Migration 0001 is never edited.

-- ---------------------------------------------------------------- sources: provenance columns
ALTER TABLE sources ADD COLUMN corpus_origin TEXT
    CHECK (corpus_origin IS NULL OR corpus_origin IN (
        'assignment_provided','reconstructed_replacement','additional_educational'));
ALTER TABLE sources ADD COLUMN scheme_id TEXT;
ALTER TABLE sources ADD COLUMN plan_type TEXT NOT NULL DEFAULT 'not_applicable'
    CHECK (plan_type IN ('direct','regular','not_applicable'));
ALTER TABLE sources ADD COLUMN fetch_status TEXT NOT NULL DEFAULT 'not_fetched'
    CHECK (fetch_status IN ('not_fetched','fetched','access_denied','http_error','network_error',
                            'robots_disallowed','invalid_content_type','too_large',
                            'redirect_rejected','ssrf_blocked'));
ALTER TABLE sources ADD COLUMN last_fetch_attempt_at TEXT;

-- ---------------------------------------------------------------- source_revisions: snapshot metadata
-- content_sha256 (from v1) is the SHA-256 of the canonical extracted snapshot.
ALTER TABLE source_revisions ADD COLUMN raw_sha256 TEXT
    CHECK (raw_sha256 IS NULL OR length(raw_sha256) = 64);
ALTER TABLE source_revisions ADD COLUMN extraction_status TEXT
    CHECK (extraction_status IS NULL OR extraction_status IN (
        'complete','partial','empty','dynamic_placeholder','layout_changed'));
ALTER TABLE source_revisions ADD COLUMN extractor_version TEXT;
ALTER TABLE source_revisions ADD COLUMN effective_date TEXT;
ALTER TABLE source_revisions ADD COLUMN block_count INTEGER CHECK (block_count IS NULL OR block_count >= 0);
ALTER TABLE source_revisions ADD COLUMN fact_count INTEGER CHECK (fact_count IS NULL OR fact_count >= 0);
ALTER TABLE source_revisions ADD COLUMN flags TEXT NOT NULL DEFAULT '';

-- ---------------------------------------------------------------- fetch attempts (audit, metadata only)
CREATE TABLE source_fetch_attempts (
    attempt_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id            TEXT NOT NULL REFERENCES sources(source_id) ON DELETE RESTRICT,
    attempted_at         TEXT NOT NULL,
    fetch_status         TEXT NOT NULL CHECK (fetch_status IN (
                            'fetched','access_denied','http_error','network_error',
                            'robots_disallowed','invalid_content_type','too_large',
                            'redirect_rejected','ssrf_blocked')),
    http_status          INTEGER CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
    extraction_status    TEXT CHECK (extraction_status IS NULL OR extraction_status IN (
                            'complete','partial','empty','dynamic_placeholder','layout_changed')),
    revision             INTEGER,
    reason_code          TEXT
);
CREATE INDEX ix_fetch_attempts_source ON source_fetch_attempts (source_id, attempted_at);

-- A source may be 'verified' only while it has at least one stored revision.
CREATE TRIGGER trg_sources_verified_needs_revision
BEFORE UPDATE OF verification_status ON sources
WHEN NEW.verification_status = 'verified'
 AND NOT EXISTS (SELECT 1 FROM source_revisions r WHERE r.source_id = NEW.source_id)
BEGIN
    SELECT RAISE(ABORT, 'verified source requires a stored revision');
END;

CREATE TRIGGER trg_sources_insert_not_verified
BEFORE INSERT ON sources
WHEN NEW.verification_status = 'verified'
BEGIN
    SELECT RAISE(ABORT, 'verified source requires a stored revision');
END;
