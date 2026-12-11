"""Streamlit foundation page (AppTest) and CLI jobs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fixtures.synthetic import SYNTH_PAN

from groww_capstone.jobs import import_reviews, init_db
from groww_capstone.storage.db import load_migrations

APP = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"


def test_init_db_cli(clean_env: Path, capsys) -> None:
    assert init_db.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"ok": True, "schema_version": len(load_migrations()), "database_backend": "sqlite",
                   "runtime_dir_in_onedrive": False}
    assert (clean_env / "capstone.db").exists()


def test_import_cli_prints_summary_without_review_text(clean_env: Path, write_csv, capsys) -> None:
    path = write_csv([
        {"reviewId": "cli-1", "content": f"KYC failed with PAN {SYNTH_PAN} twice.", "score": "1",
         "at": "2026-09-15"},
        {"reviewId": "cli-2", "content": "Order screen is confusing for new users.", "score": "3",
         "at": "2026-09-16"},
    ])
    assert import_reviews.main(["--csv", str(path), "--dataset", "historical"]) == 0
    out = capsys.readouterr().out
    summary = json.loads(out)["summary"]
    assert summary["rows_imported"] == 2 and summary["rows_redacted"] == 1
    assert summary["period_label"].startswith("Historical dataset")
    assert SYNTH_PAN not in out and "KYC failed" not in out and "confusing" not in out


def test_import_cli_reports_safe_errors(clean_env: Path, tmp_path: Path, capsys) -> None:
    assert import_reviews.main(["--csv", str(tmp_path / "missing.csv"), "--dataset", "live"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_streamlit_shell_renders_overview(clean_env: Path) -> None:
    """Phase 8: the shell opens on Overview; health is reported, the index is honestly missing."""
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP), default_timeout=60).run()
    assert not at.exception
    assert [t.value for t in at.title] == ["Overview"]
    text = " ".join(m.value for m in at.markdown) + " ".join(c.value for c in at.caption)
    assert "Database" in text and "Knowledge index" in text
    assert "Unavailable or failed" in text  # no index in a fresh runtime dir


def test_official_sources_page_discloses_reconstructed_corpus(clean_env: Path) -> None:
    from streamlit.testing.v1 import AppTest

    page = APP.parent / "views" / "official_sources.py"
    at = AppTest.from_file(str(page), default_timeout=60).run()
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    # honest source registry status: reconstructed corpus, never "assignment-provided"
    assert any("Reconstructed official corpus" in i.value for i in at.info)
    assert "assignment\\-sources\\-unverified" in text or "assignment-sources-unverified" in text
    assert any("Index unavailable" in w.value for w in at.warning)


# Phase 4 implemented groww_capstone.compliance (the reviewer) and Phase 7 groww_capstone.delivery
# (MCP client and execution gateway); they are no longer placeholders.
@pytest.mark.parametrize("module", ["groww_capstone.graphs"])
def test_future_modules_declare_planned_status(module: str) -> None:
    import importlib

    doc = importlib.import_module(module).__doc__ or ""
    assert "PLANNED" in doc and "Not implemented" in doc
