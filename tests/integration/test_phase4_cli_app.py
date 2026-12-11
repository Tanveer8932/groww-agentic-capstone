"""Phase 4: investor queue CLI and the minimal Streamlit queue page (offline, fresh runtime dir).

The fresh runtime directory has no index, so factual questions take the explicit
"knowledge unavailable" fallback — which is itself a required behaviour.
"""

from __future__ import annotations

import json
from pathlib import Path

from fixtures.synthetic import SYNTH_PAN

from groww_capstone.jobs import investor_queue as cli

APP_PAGE = Path(__file__).resolve().parents[2] / "app" / "views" / "investor_queue.py"
Q = "What is the exit load of HDFC Mid Cap Fund?"


def _out(capsys) -> object:  # type: ignore[no-untyped-def]
    return json.loads(capsys.readouterr().out)


def test_cli_submit_process_inspect(clean_env: Path, capsys) -> None:
    assert cli.run(["submit", "--question", Q, "--idempotency-key", "cli-1"]) == 0
    sub = _out(capsys)
    assert sub["accepted"] and sub["created"] and Q not in json.dumps(sub)  # never echoed
    qid = sub["question_id"]
    assert cli.run(["submit", "--question", Q, "--idempotency-key", "cli-1"]) == 0
    assert _out(capsys)["question_id"] == qid  # double submission returns the same question
    assert cli.run(["process", "--question-id", qid]) == 0
    assert _out(capsys)["status"] == "completed"
    assert cli.run(["process", "--question-id", qid]) == 0
    assert _out(capsys)["status"] == "skipped"  # idempotent
    assert cli.run(["list"]) == 0
    listing = _out(capsys)
    assert listing["counts"] == {"awaiting_human_review": 1}
    assert "text" not in json.dumps(listing["questions"][0])  # metadata only
    assert cli.run(["show-draft", "--question-id", qid]) == 0
    view = _out(capsys)
    assert view["awaiting_human_review"] and view["kind"] == "insufficient_evidence"
    assert "index is not available" in view["customer_facing_text"]
    assert view["internal_routing_note"] not in view["customer_facing_text"]
    assert cli.run(["findings", "--question-id", qid]) == 0
    assert _out(capsys)[0]["verdict"] == "pass"
    assert cli.run(["trace", "--question-id", qid]) == 0
    stages = [e["stage"] for e in _out(capsys)[0]["trace"]]
    assert stages[:2] == ["intake", "orchestrate"] and stages[-1] == "finalize"
    assert cli.run(["eligible", "--week", "2026-W50", "--include-synthetic"]) == 0
    assert isinstance(_out(capsys), list)


def test_cli_rejects_identifier_only_input_without_echo(clean_env: Path, capsys) -> None:
    assert cli.run(["submit", "--question", SYNTH_PAN]) == 3
    out = capsys.readouterr().out
    assert SYNTH_PAN not in out and json.loads(out)["rejection_code"] == "privacy_rejected"


def test_cli_process_pending_and_refusal(clean_env: Path, capsys) -> None:
    assert cli.run(["submit", "--question", "Should I buy HDFC Mid Cap Fund?"]) == 0
    qid = _out(capsys)["question_id"]
    assert cli.run(["process-pending"]) == 0
    assert [o["status"] for o in _out(capsys)] == ["completed"]
    assert cli.run(["show-draft", "--question-id", qid]) == 0
    assert _out(capsys)["kind"] == "refusal"


def test_streamlit_queue_page_submit_process_and_inspect(clean_env: Path) -> None:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP_PAGE), default_timeout=60).run()
    assert not at.exception
    assert [t.value for t in at.title] == ["Investor Queue"]
    at.text_area[0].input(Q)
    next(b for b in at.button if b.label == "Submit question").click().run()  # form submit
    assert not at.exception
    assert any("Question received" in s.value for s in at.success)
    # The submitted text is not echoed in messages or markdown (the privacy-SANITIZED stored
    # text is shown deliberately, in its own labelled code block, when inspecting). Whether the
    # form widget itself is reset is Streamlit's clear_on_submit behaviour, which AppTest's
    # element model does not reflect, so it is not asserted here.
    shown = [m.value for m in at.markdown] + [s.value for s in at.success]
    assert not any(Q in (v or "") for v in shown)
    process = next(b for b in at.button if b.label == "Process this question")
    process.click().run()
    assert not at.exception
    labels = [b.label for b in at.button]
    assert not any(word in " ".join(labels).lower() for word in ("approve", "reject", "send"))
    md = " ".join(m.value for m in at.markdown).lower()
    assert "awaiting human review" in md and "insufficient" in md
    assert "Internal routing note" in [t.label for t in at.tabs]
    assert "round 1" in md
    assert not at.query_params  # nothing in the URL


def test_live_llm_smoke_is_pending_and_offline_without_opt_in(clean_env: Path, capsys,
                                                               monkeypatch) -> None:
    from groww_capstone.jobs import live_llm_smoke

    assert live_llm_smoke.run([]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["live_validation"] == "pending" and out["executed"] is False
    assert out["groq_api_key"] == "not set"
    # even with --confirm-live, nothing runs while configuration is incomplete
    assert live_llm_smoke.run(["--confirm-live"]) == 0
    assert json.loads(capsys.readouterr().out)["executed"] is False
    # a configured key is reported only as "set", never echoed
    monkeypatch.setenv("GROQ_API_KEY", "gsk_synthetic_not_a_real_key")
    assert live_llm_smoke.run([]) == 0
    text = capsys.readouterr().out
    assert "gsk_synthetic" not in text and json.loads(text)["groq_api_key"] == "set"
