"""Phase 6 CLIs and the minimal Streamlit updates (offline, clean environment, no index)."""

from __future__ import annotations

import json
from pathlib import Path

from groww_capstone.jobs import canonical as canonical_cli
from groww_capstone.jobs import live_llm_smoke
from groww_capstone.jobs import questions as questions_cli

APP = Path(__file__).resolve().parents[2] / "app" / "views"


def _out(capsys) -> dict:  # type: ignore[no-untyped-def]
    return json.loads(capsys.readouterr().out)


def test_questions_cli_analyse_and_groups_on_an_empty_week(clean_env: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert questions_cli.run(["analyse", "--week", "2026-W50", "--store"]) == 0
    out = _out(capsys)
    assert out["eligible_occurrences"] == 0 and out["groups"] == [] and out["threshold"] == 5
    assert out["data_label"].startswith("investor questions")
    assert questions_cli.run(["groups", "--week", "2026-W50"]) == 0
    view = _out(capsys)
    assert view["analysis_id"] == out["analysis_id"] and view["group_count"] == 0
    assert questions_cli.run(["show", "--analysis-id", "qfa_unknownunknown"]) == 3


def test_canonical_cli_is_read_only_and_safe_without_index(clean_env: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert canonical_cli.run(["library"]) == 0
    assert _out(capsys)["explainers"] == []
    assert canonical_cli.run(["eligibility", "--question", "What documents are required for KYC?"]) == 3
    assert _out(capsys)["error"] == "index_unavailable"
    assert canonical_cli.run(["history"]) == 0
    assert _out(capsys) == []


def test_live_smoke_readiness_covers_both_loops_and_never_runs_unconfirmed(clean_env: Path,
                                                                           capsys) -> None:  # type: ignore[no-untyped-def]
    assert live_llm_smoke.run([]) == 0
    out = _out(capsys)
    assert out["executed"] is False and "WEEKLY_USE_LLM is not true" in out["reasons"]


def test_weekly_page_shows_recurring_question_section(clean_env: Path, capsys, write_csv) -> None:  # type: ignore[no-untyped-def]
    from streamlit.testing.v1 import AppTest

    from groww_capstone.jobs import weekly as weekly_cli

    rows = [{"reviewId": f"p6-{i}", "content": text, "score": "2", "at": f"2026-03-0{2 + i % 5}"}
            for i, text in enumerate([
                "Customer support kept me on hold and nobody replied to my chat at all.",
                "Raised a ticket and support still has not responded after a week.",
                "My UPI payment failed in the app but the money stays blocked in my bank.",
                "Payment shows failed every time I add money through net banking.",
                "After the latest update the navigation buttons are hidden on the screen.",
                "The new update made the app slow and the back button behaves strangely."])]
    assert weekly_cli.run(["import", "--csv", str(write_csv(rows)), "--dataset", "historical"]) == 0
    capsys.readouterr()
    at = AppTest.from_file(str(APP / "weekly_pulse.py"), default_timeout=90).run()
    assert not at.exception
    next(b for b in at.button if b.label == "Run weekly analysis").click().run()
    assert not at.exception
    assert "Recurring questions" in [t.label for t in at.tabs]
    md = " ".join(m.value for m in at.markdown)
    assert "No recurring investor question reached 5 occurrences this week." in md
    labels = " ".join(b.label for b in at.button).lower()
    assert not any(w in labels for w in ("approve", "publish", "send"))
