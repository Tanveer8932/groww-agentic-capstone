"""Phase 4: migration 0003 (table rebuild under the FK-off procedure) and review-ID remediation."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from groww_capstone.feedback.ingestion import external_id_is_safe
from groww_capstone.jobs.remediate_review_ids import apply, audit, remediated_external_id
from groww_capstone.storage.db import Database, load_migrations

NOW = "2026-12-06T10:00:00.000000Z"
# A synthetic UUID-shaped ID with a 10-digit group: fails the Phase 3 intake rule.
UNSAFE_UUID = "1b2c3d4e-5f60-4a7b-8c9d-1234567890ab"
SAFE_UUID = "1b2c3d4e-5f60-4a7b-8c9d-0e1f2a3b4c5d"


def _v2_database(path: Path) -> sqlite3.Connection:
    """A database at schema v2 with Phase 2/3-style data, built from the real migrations."""
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL,"
                 " checksum TEXT NOT NULL, applied_at TEXT NOT NULL)")
    for m in load_migrations()[:2]:
        conn.executescript(f"BEGIN;\n{m.sql}\nINSERT INTO schema_migrations VALUES ({m.version},"
                           f" '{m.name}', '{m.checksum}', '{NOW}');\nPRAGMA user_version ="
                           f" {m.version};\nCOMMIT;")
    conn.execute("INSERT INTO review_imports VALUES ('imp_abcdefghij','historical','synthetic',"
                 f"'{'a' * 64}','v1','{{}}','{NOW}')")
    for i, ext in enumerate((UNSAFE_UUID, SAFE_UUID)):
        conn.execute(
            "INSERT INTO reviews VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"rev_{'abcdefgh'[i] * 9}", "imp_abcdefghij", ext, "historical",
             f"synthetic review text {i}", f"{i}" * 64, 4, "2026-09-15", "2026-W38", 0, "{}", 1,
             4, NOW))
    conn.execute("INSERT INTO investor_questions (question_id, text_sanitized, origin, status,"
                 " was_redacted, received_at, iso_week, created_at, updated_at) VALUES"
                 " ('qst_legacyquestion','What is an exit load?','synthetic_fixture','drafted',0,"
                 f"'{NOW}','2026-W49','{NOW}','{NOW}')")
    conn.execute("INSERT INTO sources (source_id, title, publisher, official_url, category,"
                 " created_at, updated_at) VALUES ('syn-src','Synthetic SID','Synthetic AMC',"
                 f"'https://docs.example-amc.test/x','scheme_page','{NOW}','{NOW}')")
    conn.execute("INSERT INTO reply_drafts VALUES ('dft_legacydraftx','qst_legacyquestion',"
                 f"'factual','draft',1,'{NOW}','{NOW}')")
    conn.execute("INSERT INTO reply_draft_revisions (draft_id, revision, author, body,"
                 " routing_note, content_sha256, created_at) VALUES ('dft_legacydraftx',1,"
                 f"'agent','Legacy body.','','{'b' * 64}','{NOW}')")
    return conn


def test_v2_to_v3_migration_preserves_data_and_restores_foreign_keys(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    _v2_database(path).close()
    db = Database(path)
    assert db.schema_version() == 2
    assert db.migrate() == [v.version for v in load_migrations()[2:]]  # 3 (+ later, e.g. 4)
    assert db.schema_version() == len(load_migrations())
    assert db.query("PRAGMA foreign_keys")[0][0] == 1  # enforcement restored after the rebuild
    assert db.query("PRAGMA foreign_key_check") == []
    assert db.query("PRAGMA integrity_check")[0][0] == "ok"
    assert db.query("SELECT COUNT(*) AS n FROM reviews")[0]["n"] == 2
    q = db.query("SELECT * FROM investor_questions")[0]
    assert q["status"] == "awaiting_human_review" and q["terminal_outcome"] == "factual"
    assert q["occurrence_id"] == "occ_legacyquestion"
    d = db.query("SELECT * FROM reply_drafts")[0]
    assert d["question_id"] == "qst_legacyquestion" and d["kind"] == "factual"
    # FK enforcement is live on the rebuilt tables
    try:
        with db.transaction() as conn:
            conn.execute("INSERT INTO reply_drafts (draft_id, question_id, kind, status,"
                         " current_revision, created_at, updated_at) VALUES ('dft_orphandraftx',"
                         f"'qst_missingquestion','factual','draft',1,'{NOW}','{NOW}')")
        raise AssertionError("orphan draft accepted")
    except sqlite3.IntegrityError:
        pass
    # the rebuilt tables carry the new constraints
    names = {r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert {"trg_question_decision_final", "trg_reply_draft_decision_final",
            "trg_reply_revision_append_only", "trg_reply_revision_invalidates"} <= names
    db.close()


def test_review_id_remediation_is_targeted_transactional_and_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    _v2_database(path).close()
    db = Database(path)
    db.migrate()
    before = {r["review_id"]: dict(r) for r in db.query("SELECT * FROM reviews")}
    a = audit(db)
    assert a["external_ids_failing_intake"] == 1 and a["opaque_internal_ids"] == 2
    assert apply(db) == 1
    assert apply(db) == 0  # idempotent
    after = {r["review_id"]: dict(r) for r in db.query("SELECT * FROM reviews")}
    assert before.keys() == after.keys()  # nothing deleted; opaque IDs unchanged
    changed = [k for k in before if before[k] != after[k]]
    assert len(changed) == 1
    row_b, row_a = before[changed[0]], after[changed[0]]
    assert {k for k in row_b if row_b[k] != row_a[k]} == {"external_review_id"}
    assert row_a["external_review_id"] == remediated_external_id(UNSAFE_UUID)
    assert external_id_is_safe(row_a["external_review_id"]) and UNSAFE_UUID not in str(after)
    rem = db.query("SELECT * FROM data_remediations")
    assert len(rem) == 1 and rem[0]["target_id"] == changed[0]
    assert UNSAFE_UUID not in str([dict(r) for r in rem])
    assert audit(db)["external_ids_failing_intake"] == 0
    db.close()
