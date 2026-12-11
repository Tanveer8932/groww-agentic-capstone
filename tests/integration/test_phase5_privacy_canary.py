"""Phase 5 privacy canary: SYNTHETIC PAN, Aadhaar, account number, OTP and phone values (repeated and
reformatted) go through the real CSV ingestion and the weekly graph (with the LLM path enabled on a
fake provider so model requests and outputs can be inspected). Nothing may leak anywhere.

Assertion messages name canary *kinds* only, never values."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from fixtures import phase5
from fixtures.phase4 import llm_client
from fixtures.synthetic import SYNTH_AADHAAR, SYNTH_ACCOUNT, SYNTH_OTP, SYNTH_PAN, SYNTH_PHONE, spaced

from groww_capstone.feedback import graph as graph_mod
from groww_capstone.feedback import views
from groww_capstone.feedback.service import WeeklyRunRequest
from groww_capstone.llm.fake import FakeProvider
from groww_capstone.models.enums import DatasetKind
from groww_capstone.storage.repositories import Storage

CANARY_ROWS = [
    ("2026-03-02", 1, f"Support never replied, my PAN {SYNTH_PAN} is stuck in KYC verification."),
    ("2026-03-03", 1, f"Customer care asked for my aadhaar {spaced(SYNTH_AADHAAR)} on chat, "
                      "still no response from support."),
    ("2026-03-04", 2, f"Payment failed and money blocked in account {SYNTH_ACCOUNT} for days."),
    ("2026-03-04", 1, f"Support shared OTP {SYNTH_OTP} back to me on chat, no response after."),
    ("2026-03-05", 1, f"Call me on +91 {SYNTH_PHONE[:5]} {SYNTH_PHONE[5:]} because support never "
                      "answers my chat."),
    ("2026-03-05", 2, f"Payment failed again, PAN {SYNTH_PAN.lower()} and phone {SYNTH_PHONE}."),
]

NEEDLES = {
    "pan": [SYNTH_PAN, SYNTH_PAN.lower()],
    "aadhaar": [SYNTH_AADHAAR, spaced(SYNTH_AADHAAR)],
    "account": [SYNTH_ACCOUNT],
    "otp": [SYNTH_OTP],
    "phone": [SYNTH_PHONE, f"{SYNTH_PHONE[:5]} {SYNTH_PHONE[5:]}"],
}


def leaks(text: str) -> list[str]:
    return sorted(kind for kind, values in NEEDLES.items() if any(v in text for v in values))


def _cluster_all(system, messages):  # type: ignore[no-untyped-def]
    data = json.loads(messages[0]["content"].split("\n", 1)[1])
    keys = ["support", "payments", "app"]
    return json.dumps({
        "themes": [{"key": k, "label": f"{k.title()} issues", "description": f"{k} reviews"}
                   for k in keys],
        "assignments": [{"review_id": r["review_id"], "theme_key": keys[i % 3]}
                        for i, r in enumerate(data)]})


def _actions(system, messages):  # type: ignore[no-untyped-def]
    data = json.loads(messages[0]["content"].split("\n", 1)[1])
    return json.dumps({"actions": [
        {"theme_id": t["theme_id"], "text": "Investigate the reported problems and publish "
         "clearer in-app guidance.", "evidence_review_ids": [r["review_id"] for r in t["reviews"]]}
        for t in data]})


def test_canaries_never_leak_through_weekly_workflow(tmp_path: Path, storage: Storage,
                                                    caplog: pytest.LogCaptureFixture,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    caplog.set_level(logging.DEBUG)
    corpus = phase5.build_corpus(tmp_path, storage)
    imported = phase5.import_rows(storage, tmp_path, phase5.REVIEWS + CANARY_ROWS)
    assert imported.rows_redacted + imported.rows_rejected >= 1

    states: list[str] = []
    real_guard = graph_mod.guard_agent_state

    def recording_guard(state):  # type: ignore[no-untyped-def]
        out = real_guard(state)
        states.append(json.dumps(out, default=str))
        return out

    monkeypatch.setattr(graph_mod, "guard_agent_state", recording_guard)
    fake = FakeProvider([_cluster_all, _actions])
    client = llm_client(fake, max_requests=4)
    out = phase5.service(storage, corpus.knowledge, llm_factory=lambda: client).run(
        WeeklyRunRequest(DatasetKind.HISTORICAL, phase5.WEEK, trigger_source="test"))
    assert out.status in ("awaiting_approval", "blocked")
    assert len(fake.requests) == 2  # model requests were actually captured

    surfaces = {
        "database": "\n".join(storage.db._conn.iterdump()),  # noqa: SLF001 - test inspection
        "logs": "\n".join(r.getMessage() + json.dumps(getattr(r, "__dict__", {}), default=str)
                          for r in caplog.records),
        "agent_state": "\n".join(states),
        "model_requests": json.dumps([{"s": r.system, "m": r.messages} for r in fake.requests]),
        "model_outputs": json.dumps(fake.responses),
        "views": json.dumps([views.run_summary(storage.weekly.get(out.run_id)),
                             views.themes_view(storage, out.run_id),
                             views.pulse_view(storage, out.run_id),
                             views.traceability_view(storage, out.run_id),
                             views.explainer_view(storage, out.run_id),
                             views.findings_view(storage, out.run_id)], default=str),
    }
    storage.db.query("PRAGMA wal_checkpoint(TRUNCATE)")
    files = []
    for f in tmp_path.rglob("*"):
        if f.is_file() and f.suffix != ".csv":  # the input CSV is the test's own raw fixture
            files.append(f.read_bytes().decode("utf-8", errors="ignore"))
    surfaces["runtime_files"] = "\n".join(files)
    found = {name: leaks(text) for name, text in surfaces.items() if leaks(text)}
    assert found == {}, f"canary kinds leaked: {found}"
    # quotes never come from redacted reviews or contain placeholders
    pulse = views.pulse_view(storage, out.run_id)
    if pulse is not None:
        assert all("[" not in q["text"] for q in pulse["quotes"])


def test_failure_output_is_safe(tmp_path: Path, storage: Storage,
                                monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = phase5.build_corpus(tmp_path, storage)
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS)

    def boom(*a, **k):  # type: ignore[no-untyped-def]
        raise ValueError(f"leaky detail {SYNTH_PAN} {SYNTH_PHONE}")

    monkeypatch.setattr("groww_capstone.feedback.graph.actions_mod.propose_actions", boom)
    out = phase5.service(storage, corpus.knowledge).run(
        WeeklyRunRequest(DatasetKind.HISTORICAL, phase5.WEEK, trigger_source="test"))
    assert out.status == "failed"
    assert leaks(json.dumps(out.__dict__) + "\n".join(storage.db._conn.iterdump())) == []  # noqa: SLF001
