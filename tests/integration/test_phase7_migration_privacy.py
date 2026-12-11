"""Phase 7: migration 0006 integrity and the end-to-end privacy canary through the new boundaries
(human edits, approval previews and persistence, MCP payload construction, captured MCP transport,
execution ledger, errors, logs). SYNTHETIC canaries; mocked MCP delivery; values never printed."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fixtures.phase5 import REVIEWS, import_rows
from fixtures.phase6 import KYC_DOCS_PARAPHRASES
from fixtures.phase7 import FakeMcpServer, build_approvals, phase7_settings
from fixtures.synthetic import CANARIES, spaced

import groww_capstone.storage.db as dbmod
from groww_capstone.approvals.validation import EditRejected
from groww_capstone.delivery.gateway import DeliveryGateway
from groww_capstone.errors import AppError
from groww_capstone.investor.service import InvestorQueueService
from groww_capstone.logging import configure_logging
from groww_capstone.models.enums import ActionType, QuestionOrigin, TargetType
from groww_capstone.storage.db import Database, load_migrations
from groww_capstone.storage.repositories import Storage

KEYS = ("pan", "aadhaar", "account", "otp", "phone")


# ------------------------------------------------------------------ migration 0006
def test_v5_to_v6_migration_preserves_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
                                           ) -> None:
    all_migrations = load_migrations()
    monkeypatch.setattr(dbmod, "load_migrations",
                        lambda: [m for m in all_migrations if m.version <= 5])
    db = Database(tmp_path / "v5.db")
    db.migrate()
    assert db.schema_version() == 5
    storage = Storage(db)
    import_rows(storage, tmp_path, REVIEWS)
    svc = InvestorQueueService(storage.investor_queue, context_factory=lambda: None,  # type: ignore[arg-type,return-value]
                               now=lambda: datetime(2026, 3, 4, 6, 0, tzinfo=UTC))
    assert svc.submit(KYC_DOCS_PARAPHRASES[0], QuestionOrigin.SYNTHETIC_FIXTURE).accepted
    tables = ("reviews", "review_imports", "investor_questions", "approval_records",
              "execution_ledger", "weekly_runs", "weekly_pulses", "canonical_explainers")
    before = {t: [tuple(r) for r in db.query(f"SELECT * FROM {t} ORDER BY 1")]  # noqa: S608
              for t in tables}
    checksums = {r[0]: r[1] for r in db.query("SELECT version, checksum FROM schema_migrations")}
    monkeypatch.setattr(dbmod, "load_migrations",  # v5 -> v6 step only (0007 is Phase 9)
                        lambda: [m for m in all_migrations if m.version <= 6])
    assert db.migrate() == [6]
    assert db.schema_version() == 6 and db.query("PRAGMA foreign_key_check") == []
    assert {r[0]: r[1] for r in db.query("SELECT version, checksum FROM schema_migrations"
                                         " WHERE version <= 5")} == checksums
    for t, rows in before.items():
        after = [tuple(r) for r in db.query(f"SELECT * FROM {t} ORDER BY 1")]  # noqa: S608
        assert [r[:len(rows[0])] for r in after] == rows if rows else after == [], t
    names = {r[0] for r in db.query("SELECT name FROM sqlite_master")}
    assert {"operator_sessions", "operator_auth_events", "revision_edits",
            "external_executions", "trg_external_exec_transitions",
            "uq_external_exec_live_once"} <= names
    assert db.migrate() == []  # idempotent
    db.close()


def test_applied_migration_cannot_be_modified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
                                              ) -> None:
    from dataclasses import replace

    from groww_capstone.errors import MigrationError

    db = Database(tmp_path / "m.db")
    db.migrate()
    tampered = [replace(m, sql=m.sql + "\n-- edited") if m.version == 6 else m
                for m in load_migrations()]
    monkeypatch.setattr(dbmod, "load_migrations", lambda: tampered)
    with pytest.raises(MigrationError):
        db.migrate()


# ------------------------------------------------------------------ privacy canary
def _needles() -> set[str]:
    out: set[str] = set()
    for k in KEYS:
        v = CANARIES[k]
        out |= {v, v.lower()}
        digits = "".join(ch for ch in v if ch.isdigit())
        if len(digits) >= 6:
            out.add(digits)
    return out


def _assert_absent(blob: str, where: str) -> None:
    flat = "".join(ch for ch in blob if ch.isalnum()).lower()
    leaked = [n for n in _needles() if n.lower() in blob.lower() or n.lower() in flat]
    assert not leaked, f"{len(leaked)} canary value(s) reached {where}"


def _risky() -> list[str]:
    c = CANARIES
    return [f"My PAN is {c['pan']}", f"pan {c['pan'].lower()}",
            f"Aadhaar {spaced(c['aadhaar'])}", f"aadhaar {c['aadhaar']}",
            f"Account {c['account']}", f"OTP {c['otp']} / {' '.join(c['otp'])}",
            f"Call +91 {c['phone'][:5]} {c['phone'][5:]}", c["phone"]] * 2


def test_no_canary_reaches_approval_or_delivery_state(tmp_path: Path, clean_env: Path) -> None:
    runtime = tmp_path / "runtime"
    stream = io.StringIO()
    configure_logging("DEBUG", stream=stream, log_file=runtime / "logs" / "app.log")
    db = Database(runtime / "capstone.db")
    db.migrate()
    storage = Storage(db)
    ap = build_approvals(tmp_path / "w", storage)
    op = ap.login()
    # 1. investor intake with canaries (redacted before persistence)
    for r in _risky():
        ap.loops.ask(r + " — what documents are required for KYC?")
    # 2. human edits containing canaries are rejected (not stored, not echoed)
    draft = db.query("SELECT draft_id FROM reply_drafts ORDER BY created_at LIMIT 1")[0][0]
    body = ap.storage.weekly.pulse(ap.run_id)["body_markdown"]
    eid = ap.explainer_id
    bullets = json.loads(ap.storage.weekly.explainer(eid, 1)["bullets_json"])
    errors: list[str] = []
    for r in _risky():
        for call in (
                lambda r=r: ap.service.edit_reply(op, draft, f"Document Submission: {r}.",
                                                  expected_revision=1),
                lambda r=r: ap.service.edit_pulse(op, ap.run_id, body.replace(
                    "1. Improve KYC", f"1. {r} improve KYC"), expected_revision=1),
                lambda r=r: ap.service.edit_explainer(op, eid, [*bullets[:-1], r],
                                                      expected_revision=1)):
            with pytest.raises(EditRejected) as exc:
                call()
            errors.append(str(exc.value) + repr(exc.value) + json.dumps(exc.value.details))
    # 3. approvals, previews and both external actions (mocked delivery)
    previews = []
    for t, tid in ((TargetType.WEEKLY_PULSE, ap.run_id), (TargetType.CANONICAL_EXPLAINER, eid),
                   (TargetType.REPLY_DRAFT, draft)):
        p = ap.service.preview(op, t, tid)
        previews.append(p.snapshot.content + json.dumps(p.approvals) + str(p.blockers))
        ap.service.approve(op, t, tid, approval_id=p.approval_id,
                           expected_revision=p.snapshot.revision,
                           expected_sha256=p.snapshot.content_sha256)
    server = FakeMcpServer()
    gw = DeliveryGateway(ap.service, phase7_settings(), client_factory=lambda: server.client())
    for action in (ActionType.GOOGLE_DOCS_APPEND, ActionType.GMAIL_CREATE_DRAFT):
        pv = gw.preview(op, ap.run_id, action)
        previews.append(pv.payload.text + (pv.payload.subject or "")
                        + pv.payload.destination.display)
        aid = gw.authorize(op, ap.run_id, action, expected_payload_sha256=pv.payload.payload_sha256)
        gw.execute(op, aid, mode="dry_run")
        assert gw.execute(op, aid, mode="live").status == "succeeded"
    # 4. error handling path: a refused execution
    try:
        gw.execute(op, "apr_doesnotexistatall", mode="live")
    except AppError as exc:
        errors.append(str(exc))
    # ---- scan everything
    _assert_absent(json.dumps(server.requests), "captured MCP transport (outbound payloads)")
    _assert_absent("\n".join(previews), "approval and delivery previews")
    _assert_absent("\n".join(errors), "error messages")
    for table in ("approval_records", "revision_edits", "external_executions",
                  "operator_sessions", "operator_auth_events", "reply_draft_revisions",
                  "weekly_pulses", "canonical_explainers", "pulse_action_ideas",
                  "investor_questions", "reviewer_findings"):
        rows = db.query(f"SELECT * FROM {table}")  # noqa: S608
        _assert_absent(json.dumps([list(r) for r in rows], default=str), f"table {table}")
    assert db.query("SELECT COUNT(*) FROM revision_edits")[0][0] == 0  # no unsafe edit persisted
    storage.close()
    _assert_absent(stream.getvalue(), "log stream")
    for f in runtime.rglob("*"):
        if f.is_file():
            _assert_absent(f.read_bytes().decode("utf-8", "ignore"), f"runtime file {f.name}")
