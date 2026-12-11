"""Audit stored reviews against the CURRENT intake privacy rules; optionally remediate (Phase 4).

    python -m groww_capstone.jobs.remediate_review_ids            # audit only (default)
    python -m groww_capstone.jobs.remediate_review_ids --apply    # targeted, transactional fix

The ``reviews`` table stores the source's external review ID (for deduplication) next to an opaque
generated ``review_id`` used everywhere else. An external ID that fails the current intake check
(``feedback.ingestion.external_id_is_safe``) is replaced by a letters-only digest
(``xid_…``) of itself. The opaque ``review_id``, text, rating, dates, and every reference to the
review are unchanged, so traceability is preserved; nothing is deleted. Each change is recorded in
``data_remediations`` (opaque review ID + reason code only). Re-importing the original ID cannot
create a duplicate: the intake check rejects that ID before deduplication, and the text hash is
unique.

Output is counts only — never an identifier or review text.
"""

from __future__ import annotations

import argparse
import json
import sys

from groww_capstone.config import load_settings
from groww_capstone.errors import AppError
from groww_capstone.feedback.ingestion import _EXTERNAL_ID_RE, external_id_is_safe
from groww_capstone.logging import configure_logging
from groww_capstone.models.common import digest_id, new_id, sha256_text
from groww_capstone.privacy.detector import PRIVACY_RULES_VERSION, default_service
from groww_capstone.storage.db import Database
from groww_capstone.storage.factory import open_storage
from groww_capstone.timeutils import isoformat_utc, utc_now

REASON = "external_id_fails_intake_rules"


def remediated_external_id(raw: str) -> str:
    return digest_id("xid", sha256_text("external-review-id\x1f" + raw))


def audit(db: Database) -> dict[str, object]:
    rows = db.query("SELECT review_id, external_review_id, text_sanitized FROM reviews")
    bad_ids = [r["review_id"] for r in rows
               if not (_EXTERNAL_ID_RE.match(r["external_review_id"])
                       and external_id_is_safe(r["external_review_id"]))]
    bad_text = sum(1 for r in rows if default_service.detect(r["text_sanitized"]).has_findings)
    opaque = sum(1 for r in rows if r["review_id"] != r["external_review_id"])
    return {"reviews": len(rows), "external_ids_failing_intake": len(bad_ids),
            "texts_failing_detector": bad_text, "opaque_internal_ids": opaque,
            "_targets": bad_ids}


def apply(db: Database) -> int:
    now = isoformat_utc(utc_now())
    changed = 0
    with db.transaction() as conn:
        rows = conn.execute("SELECT review_id, external_review_id FROM reviews").fetchall()
        for r in rows:
            ext = r["external_review_id"]
            if _EXTERNAL_ID_RE.match(ext) and external_id_is_safe(ext):
                continue
            new_ext = remediated_external_id(ext)
            assert external_id_is_safe(new_ext) and _EXTERNAL_ID_RE.match(new_ext)
            cur = conn.execute("UPDATE reviews SET external_review_id = ? WHERE review_id = ?"
                               " AND external_review_id = ?", (new_ext, r["review_id"], ext))
            if cur.rowcount != 1:
                raise AppError("Remediation target changed during the update.")
            conn.execute(
                "INSERT INTO data_remediations (remediation_id, kind, target_table, target_id,"
                " reason_code, rules_version, applied_at) VALUES (?,?,?,?,?,?,?)",
                (new_id("rem"), "external_review_id_replaced", "reviews", r["review_id"], REASON,
                 PRIVACY_RULES_VERSION, now))
            changed += 1
    return changed


def run(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="groww_capstone.jobs.remediate_review_ids")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        storage = open_storage(settings)
        try:
            before = audit(storage.db)
            changed = apply(storage.db) if args.apply else 0
            after = audit(storage.db)
            fk = storage.db.query("PRAGMA foreign_key_check")
        finally:
            storage.close()
        before.pop("_targets"), after.pop("_targets")
        print(json.dumps({"ok": True, "mode": "apply" if args.apply else "audit",
                          "before": before, "changed": changed, "after": after,
                          "foreign_key_violations": len(fk)}, indent=2))
        return 0
    except AppError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
