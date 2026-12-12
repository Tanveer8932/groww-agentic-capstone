"""Phase 3 CLI wiring (offline): metadata-only output, safe failures, privacy guard on diagnostics."""

from __future__ import annotations

import json
from pathlib import Path

from fixtures.synthetic import SYNTH_OTP, SYNTH_PAN
from groww_capstone.config import load_settings
from groww_capstone.jobs import index as index_cli
from groww_capstone.jobs import rag_smoke
from groww_capstone.jobs import sources as sources_cli
from groww_capstone.knowledge.embeddings import HashingEmbedder


def _json(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


def test_sources_validate_status_coverage_and_snapshots(clean_env: Path, capsys) -> None:
    settings = load_settings()
    assert sources_cli.run(["validate"], settings=settings) == 0
    out = _json(capsys)
    assert out["sources"] == 44 and "assignment_provided" not in out["corpus_origins"]
    assert sources_cli.run(["status"], settings=settings) == 0
    out = _json(capsys)
    assert "Reconstructed" in out["corpus_disclosure"]
    assert all(s["verification_status"] == "unverified" for s in out["sources"])  # fresh dir
    assert sources_cli.run(["coverage"], settings=settings) == 0
    out = _json(capsys)
    assert out["index_available"] is False
    assert all(v == "unsupported" for s in out["schemes"] for v in s["topics"].values())
    assert sources_cli.run(["verify-snapshots"], settings=settings) == 0
    assert all(r["snapshot"] == "none" for r in _json(capsys)["results"])


def test_ingest_rejects_unknown_source_ids(clean_env: Path, capsys) -> None:
    assert sources_cli.run(["ingest", "--source", "not-registered"],
                           settings=load_settings()) == 2
    assert _json(capsys)["ok"] is False


def test_index_commands_fail_safely_without_an_index(clean_env: Path, capsys) -> None:
    settings = load_settings()
    assert index_cli.run(["verify"], settings=settings) == 2
    out = _json(capsys)
    assert out["ok"] is False and "index" in out["error"].lower()
    assert index_cli.run(["build"], settings=settings, embedder=HashingEmbedder()) == 2
    assert "verified official source" in _json(capsys)["error"]
    assert rag_smoke.run(["--builtin"], settings=settings, embedder=HashingEmbedder()) == 2


def test_diagnostics_never_echo_sensitive_queries(clean_env: Path, capsys) -> None:
    rc = index_cli.run(["diagnose", "--query", f"pan {SYNTH_PAN}"], settings=load_settings(),
                       embedder=HashingEmbedder())
    out = capsys.readouterr().out
    assert rc == 2 and SYNTH_PAN not in out  # redacted by the guard, then no index: still safe
    rc = index_cli.run(["diagnose", "--query", SYNTH_OTP], settings=load_settings(),
                       embedder=HashingEmbedder())
    out = capsys.readouterr().out
    assert rc == 2 and SYNTH_OTP not in out
    assert json.loads(out)["stage"] == "privacy_guard"  # ambiguous: rejected before index access
