"""Phase 7: approval CLI and the Streamlit Approval Center (same authenticated service).

Operators here are configured only for the temporary test runtime; approvals are TEST approvals in a
temporary database; external execution is dry-run only (nothing is sent)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fixtures.phase7 import DOC_ID, RECIPIENT, build_approvals

from groww_capstone.approvals.auth import hash_password
from groww_capstone.jobs import approvals as cli
from groww_capstone.storage.db import Database
from groww_capstone.storage.repositories import Storage

APP = Path(__file__).resolve().parents[2] / "app" / "views" / "approval_center.py"
PW = "carol-cli-password-1"


def _out(capsys) -> object:  # type: ignore[no-untyped-def]
    lines = capsys.readouterr().out.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln in ("{", "[", "[]"))  # skip log lines
    return json.loads("\n".join(lines[start:]))


@pytest.fixture
def operator_env(clean_env: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OPERATOR_ACCOUNTS", f"carol:{hash_password(PW, iterations=100_000)}")
    monkeypatch.setenv("GROWW_OPERATOR_PASSWORD", PW)
    return clean_env


def test_cli_requires_configured_operators(clean_env: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert cli.run(["pending", "--operator", "carol"]) == 2
    assert "OPERATOR_ACCOUNTS is not configured" in capsys.readouterr().out


def test_cli_rejects_wrong_password(operator_env: Path, monkeypatch: pytest.MonkeyPatch,
                                    capsys) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("GROWW_OPERATOR_PASSWORD", "not-the-password")
    assert cli.run(["pending", "--operator", "carol"]) == 2
    assert "authentication failed" in capsys.readouterr().out.lower()


def test_cli_hash_password_prints_hash_only(monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "a-new-operator-pass")
    assert cli.run(["hash-password"]) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith("pbkdf2_sha256$") and "a-new-operator-pass" not in out


def test_cli_mcp_smoke_is_offline_and_labelled_mocked(clean_env: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert cli.run(["mcp-smoke"]) == 0
    out = _out(capsys)
    assert "MOCKED" in out["label"] and out["gmail_send_email_refused_before_io"] is True
    assert cli.run(["mcp-smoke", "--check-endpoint"]) == 2  # network needs explicit confirmation


def test_cli_full_flow_on_test_runtime(operator_env: Path, monkeypatch: pytest.MonkeyPatch,
                                       tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    db = Database(operator_env / "capstone.db")
    db.migrate()
    ap = build_approvals(tmp_path / "w", Storage(db))
    db.close()
    monkeypatch.setenv("EXTERNAL_ACTION_MODE", "dry_run")
    monkeypatch.setenv("GOOGLE_DOCS_DOCUMENT_ID", DOC_ID)
    monkeypatch.setenv("GMAIL_DRAFT_RECIPIENTS", RECIPIENT)
    target = f"weekly_pulse:{ap.run_id}"
    assert cli.run(["pending", "--operator", "carol"]) == 0
    assert any(p["target"] == target for p in _out(capsys))  # type: ignore[union-attr]
    assert cli.run(["preview", "--operator", "carol", "--target", target]) == 0
    pv = _out(capsys)
    assert pv["approvable"] and pv["content"].startswith("# Groww Weekly Review Pulse")  # type: ignore[index]
    assert cli.run(["approve", "--operator", "carol", "--target", target, "--approval-id",
                    pv["approval_id"], "--revision", "1", "--sha256", "0" * 64]) == 2  # type: ignore[index]
    assert "stale_preview" in capsys.readouterr().out
    assert cli.run(["approve", "--operator", "carol", "--target", target, "--approval-id",
                    pv["approval_id"], "--revision", "1", "--sha256",  # type: ignore[index]
                    pv["content_sha256"]]) == 0  # type: ignore[index]
    assert _out(capsys)["approver"] == "operator:carol"  # type: ignore[index]
    assert cli.run(["docs-preview", "--operator", "carol", "--run-id", ap.run_id]) == 0
    docs = _out(capsys)
    assert DOC_ID not in json.dumps(docs) and docs["tool"] == "google_docs_append_content"  # type: ignore[index]
    assert cli.run(["gmail-preview", "--operator", "carol", "--run-id", ap.run_id]) == 0
    assert RECIPIENT not in json.dumps(_out(capsys))
    assert cli.run(["authorize", "--operator", "carol", "--run-id", ap.run_id, "--action", "docs",
                    "--payload-sha256", docs["payload_sha256"]]) == 0  # type: ignore[index]
    auth_id = _out(capsys)["authorization_id"]  # type: ignore[index]
    assert cli.run(["execute", "--operator", "carol", "--authorization-id", auth_id, "--mode",
                    "live"]) == 2  # live requires --confirm-live (and live mode)
    capsys.readouterr()
    assert cli.run(["execute", "--operator", "carol", "--authorization-id", auth_id, "--mode",
                    "dry_run"]) == 0
    res = _out(capsys)
    assert res["status"] == "dry_run_completed" and res["delivered"] is False  # type: ignore[index]
    assert cli.run(["ledger", "--operator", "carol"]) == 0
    assert [e["status"] for e in _out(capsys)] == ["dry_run_completed"]  # type: ignore[union-attr]
    assert cli.run(["history", "--operator", "carol", "--target", target]) == 0
    hist = _out(capsys)
    assert {a["approval_kind"] for a in hist["approvals"]} == {"content_approval",  # type: ignore[index]
                                                               "action_authorization"}


# ------------------------------------------------------------------ Streamlit Approval Center
def test_approval_center_requires_configured_operators(clean_env: Path) -> None:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP), default_timeout=90).run()
    assert any("No operator accounts are configured" in e.value for e in at.error)
    assert not at.button  # no controls without authentication


def test_approval_center_sign_in_and_controls(operator_env: Path, tmp_path: Path) -> None:
    from streamlit.testing.v1 import AppTest

    db = Database(operator_env / "capstone.db")
    db.migrate()
    build_approvals(tmp_path / "w", Storage(db))
    db.close()
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    assert [b.label for b in at.button] == ["Sign in"]  # nothing but sign-in before auth
    at.text_input[0].input("carol")
    at.text_input[1].input("wrong-password-value")
    at.button[0].click().run()
    assert any("authentication failed" in e.value.lower() for e in at.error)
    at.text_input[0].input("carol")
    at.text_input[1].input(PW)
    at.button[0].click().run()
    assert any("operator:carol" in s.value for s in at.success)
    labels = [b.label for b in at.button]
    assert "Approve this exact revision" in labels and "Reject" in labels
    assert "Authorize this action only" in labels and "Execute" in labels
    execute = [b for b in at.button if b.label == "Execute"]
    assert all(b.disabled for b in execute)  # disabled mode / no authorization
    authorize = [b for b in at.button if b.label == "Authorize this action only"]
    assert all(b.disabled for b in authorize)  # pulse not yet approved
