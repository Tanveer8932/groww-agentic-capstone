"""Phase 5: weekly CLI and the minimal Streamlit weekly page (offline, fresh runtime dir).

The fresh runtime directory has no official index, so explainers are honestly blocked
(``no_index``) — itself a required behaviour."""

from __future__ import annotations

import json
from pathlib import Path

from fixtures import phase5

from groww_capstone.jobs import weekly as cli

APP_PAGE = Path(__file__).resolve().parents[2] / "app" / "views" / "weekly_pulse.py"


def _out(capsys) -> object:  # type: ignore[no-untyped-def]
    return json.loads(capsys.readouterr().out)


def _import(clean_env: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    csv_path = phase5.write_reviews_csv(clean_env.parent / "weekly.csv", phase5.REVIEWS)
    assert cli.run(["import", "--csv", str(csv_path), "--dataset", "historical",
                    "--label", "synthetic-test"]) == 0
    assert _out(capsys)["summary"]["rows_imported"] == 12


def test_cli_full_weekly_cycle(clean_env: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    _import(clean_env, capsys)
    assert cli.run(["run", "--mode", "historical", "--week", phase5.WEEK, "--min-reviews", "5",
                    "--trigger", "scheduler"]) == 0
    out = _out(capsys)
    assert out["status"] == "awaiting_approval" and out["external_actions_executed"] is False
    assert out["explainer_outcome"] == "blocked"  # no index in a fresh runtime dir
    run_id = out["run_id"]
    assert cli.run(["run", "--mode", "historical", "--week", phase5.WEEK]) == 0
    assert _out(capsys)["reused"] is True  # idempotent
    assert cli.run(["list"]) == 0
    runs = _out(capsys)
    assert runs[0]["trigger"] == "scheduler" and runs[0]["awaiting_human_approval"]
    assert cli.run(["show-pulse", "--run-id", run_id]) == 0
    pulse = _out(capsys)["pulse"]
    assert pulse["word_count"] <= 250 and len(pulse["quotes"]) == 3 and len(pulse["actions"]) == 3
    assert cli.run(["themes", "--run-id", run_id]) == 0
    themes = _out(capsys)
    assert 3 <= len(themes) <= 5
    assert cli.run(["trace-reviews", "--run-id", run_id]) == 0
    trace = _out(capsys)
    assert sum(len(v) for v in trace["theme_members"].values()) == sum(
        t["review_count"] for t in themes)
    assert all(rid.startswith("rev_") for v in trace["theme_members"].values() for rid in
               (m["review_id"] for m in v))
    assert "syn-review" not in json.dumps(trace)  # external review IDs are never shown
    assert cli.run(["explainer", "--run-id", run_id]) == 0
    assert "no_index" in _out(capsys)["reason_codes"]
    assert cli.run(["findings", "--run-id", run_id]) == 0
    assert _out(capsys) == []
    assert cli.run(["trace", "--run-id", run_id]) == 0
    assert _out(capsys)[-1]["stage"] == "approval_gate"
    assert cli.run(["preview", "--run-id", run_id, "--kind", "docs"]) == 0
    pv = _out(capsys)
    assert pv["preview_only"] and pv["external_actions_executed"] is False
    assert pv["content"] == pulse["body_markdown"]
    assert cli.run(["preview", "--run-id", run_id, "--kind", "explainer"]) == 3
    capsys.readouterr()
    assert cli.run(["explainers"]) == 0
    assert _out(capsys) == []


def test_cli_live_previous_week_without_live_data(clean_env: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    _import(clean_env, capsys)  # historical data exists, but live mode must not use it
    assert cli.run(["run", "--mode", "live", "--previous-week"]) == 0
    out = _out(capsys)
    assert out["status"] == "insufficient_data" and out["input_review_count"] == 0


def test_cli_errors_are_safe(clean_env: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert cli.run(["run", "--mode", "historical", "--week", "2026-W99"]) == 2
    assert _out(capsys) == {"ok": False, "error": "[WINDOW_INVALID] Expected an ISO week like "
                                                  "2026-W38."}
    assert cli.run(["preview", "--run-id", "wrun_doesnotexist", "--kind", "docs"]) == 2
    assert _out(capsys)["ok"] is False


def test_cli_offline_smoke(clean_env: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert cli.run(["smoke"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["label"].startswith("SYNTHETIC")
    assert out["outcome"]["status"] == "awaiting_approval"
    assert out["external_actions_executed"] is False


def test_streamlit_weekly_page_runs_and_shows_states(clean_env: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    from streamlit.testing.v1 import AppTest

    _import(clean_env, capsys)
    at = AppTest.from_file(str(APP_PAGE), default_timeout=90).run()
    assert not at.exception
    assert [t.value for t in at.title] == ["Weekly Pulse"]
    md = " ".join(m.value for m in at.markdown)
    assert "HISTORICAL" in md and "2026-03-02 to 2026-03-07" in md  # stored date range
    run_btn = next(b for b in at.button if b.label == "Run weekly analysis")
    run_btn.click().run()
    assert not at.exception
    md = " ".join(m.value for m in at.markdown)
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Word count (measured)"].endswith("/ 250")
    assert metrics["Verified quotes"] == "3 / 3" and metrics["Action proposals"] == "3 / 3"
    assert "Awaiting approval" in md  # status label of the run
    assert any("Awaiting human approval" in i.value for i in at.info)
    assert any(e.value.startswith("Blocked:") for e in at.error)  # explainer blocked (no index)
    labels = " ".join(b.label for b in at.button).lower()
    assert not any(w in labels for w in ("approve", "reject", "send", "publish", "deliver"))
    assert not at.query_params
