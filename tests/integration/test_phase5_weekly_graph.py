"""Phase 5: the weekly LangGraph workflow end to end (offline; SYNTHETIC reviews and corpus)."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from fixtures import phase5
from fixtures.phase4 import llm_client

from groww_capstone.errors import StorageError
from groww_capstone.feedback import graph as graph_mod
from groww_capstone.feedback.service import WeeklyRunRequest
from groww_capstone.llm.base import LlmProviderError
from groww_capstone.llm.fake import FakeProvider
from groww_capstone.models.common import new_id
from groww_capstone.models.domain import InvestorQuestion
from groww_capstone.models.enums import DatasetKind, QuestionOrigin
from groww_capstone.rag.canonical import SqliteCanonicalExplainerLookup
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import utc_now

H = DatasetKind.HISTORICAL


@pytest.fixture
def setup(tmp_path: Path, storage: Storage):  # type: ignore[no-untyped-def]
    corpus = phase5.build_corpus(tmp_path, storage)
    phase5.import_rows(storage, tmp_path, phase5.REVIEWS)
    return storage, corpus


def _req(**kw) -> WeeklyRunRequest:  # type: ignore[no-untyped-def]
    return WeeklyRunRequest(H, kw.pop("week", phase5.WEEK), trigger_source="test", **kw)


def test_automatic_execution_to_approval_gate(setup) -> None:  # type: ignore[no-untyped-def]
    storage, corpus = setup
    out = phase5.service(storage, corpus.knowledge).run(_req())
    assert out.status == "awaiting_approval" and not out.reused
    assert (out.input_review_count, out.eligible_review_count) == (12, 12)
    assert out.pulse_outcome == "completed" and out.explainer_outcome == "completed"
    assert out.llm_requests == 0
    run = storage.weekly.get(out.run_id)
    stages = [e["stage"] for e in json.loads(run["trace_json"])]
    assert stages[0] == "initialize" and stages[-1] == "approval_gate"
    for s in ("discover_themes", "assign_reviews", "rank_themes", "detect_confusion",
              "select_quotes", "propose_actions", "compose_pulse", "retrieve_evidence",
              "generate_explainer", "validate", "persist"):
        assert s in stages
    pulse = storage.weekly.pulse(out.run_id)
    assert pulse["status"] == "in_review" and pulse["word_count"] <= 250
    assert len(storage.weekly.quotes(pulse["pulse_id"])) == 3
    assert len(storage.weekly.actions(pulse["pulse_id"])) == 3
    o = storage.weekly.explainer_outcome(out.run_id)
    e = storage.weekly.explainer(o["explainer_id"], o["explainer_revision"])
    assert e["status"] == "in_review" and e["approved_at"] is None  # pending; never auto-approved
    assert e["topic_key"] == "general.kyc"
    srcs = storage.weekly.explainer_sources(o["explainer_id"], 1)
    assert {s["source_id"] for s in srcs} == {"syn-kyc-regulator", "syn-kyc-faq"}
    assert 1 <= e["bullet_count"] <= 6
    # counts equal persisted assignments; no review counted twice
    for stored, counted in storage.weekly.persisted_theme_counts(out.run_id).values():
        assert stored == counted
    members = storage.db.query("SELECT review_id FROM theme_reviews WHERE run_id = ?",
                               (out.run_id,))
    assert len(members) == len({m["review_id"] for m in members})
    # no external writes, no approvals
    for table in ("approval_records", "execution_ledger"):
        assert storage.db.query(f"SELECT COUNT(*) n FROM {table}")[0]["n"] == 0
    assert run["external_actions"] == 0


def test_insufficient_data_is_a_valid_terminal_state(setup) -> None:  # type: ignore[no-untyped-def]
    storage, corpus = setup
    out = phase5.service(storage, corpus.knowledge, min_reviews=50).run(_req())
    assert out.status == "insufficient_data"
    run = storage.weekly.get(out.run_id)
    assert run["insufficient_reason"] == "insufficient_reviews"
    assert storage.weekly.pulse(out.run_id) is None and storage.weekly.themes(out.run_id) == []
    assert storage.weekly.explainer_outcome(out.run_id)["outcome"] == "not_applicable"
    # an empty historical week
    empty = phase5.service(storage, corpus.knowledge).run(_req(week="2026-W20"))
    assert empty.status == "insufficient_data" and empty.input_review_count == 0
    assert storage.weekly.get(empty.run_id)["insufficient_reason"] == "no_data"


def test_live_mode_never_uses_historical_data(setup) -> None:  # type: ignore[no-untyped-def]
    storage, corpus = setup
    out = phase5.service(storage, corpus.knowledge).run(
        WeeklyRunRequest(DatasetKind.LIVE, None, trigger_source="test"))
    assert out.status == "insufficient_data"
    run = storage.weekly.get(out.run_id)
    assert run["mode"] == "live" and run["insufficient_reason"] == "no_data"
    assert run["iso_week"] == "2026-W49"  # previous complete IST week before 2026-12-07
    assert "Historical" not in run["period_label"]


def test_idempotent_execution_and_explicit_rerun(setup) -> None:  # type: ignore[no-untyped-def]
    storage, corpus = setup
    svc = phase5.service(storage, corpus.knowledge)
    first = svc.run(_req())
    again = svc.run(_req())
    assert again.reused and again.run_id == first.run_id
    assert len(storage.weekly.list_runs()) == 1
    before = dict(storage.weekly.pulse(first.run_id))
    rerun = svc.run(_req(rerun=True))
    assert rerun.run_id != first.run_id and not rerun.reused
    new = storage.weekly.get(rerun.run_id)
    assert new["analysis_revision"] == 2 and new["rerun_of"] == first.run_id
    assert dict(storage.weekly.pulse(first.run_id)) == before  # earlier artefacts untouched
    # terminal runs are immutable at the DB level
    with pytest.raises(sqlite3.IntegrityError, match="terminal state"):
        storage.db.execute("UPDATE weekly_runs SET status = 'running' WHERE run_id = ?",
                           (first.run_id,))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        storage.db.execute("UPDATE weekly_pulses SET body_markdown = 'x' WHERE run_id = ?",
                           (first.run_id,))


def test_duplicate_execution_refused_and_restart_recovery(setup, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    storage, corpus = setup
    svc = phase5.service(storage, corpus.knowledge)
    calls = {"n": 0}
    real = graph_mod.run_weekly_graph

    def crash(ctx):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        raise KeyboardInterrupt  # simulates a worker dying mid-run (not caught as failure)

    monkeypatch.setattr("groww_capstone.feedback.service.run_weekly_graph", crash)
    with pytest.raises(KeyboardInterrupt):
        svc.run(_req())
    row = storage.weekly.list_runs()[0]
    assert row["status"] == "running" and storage.weekly.themes(row["run_id"]) == []
    monkeypatch.setattr("groww_capstone.feedback.service.run_weekly_graph", real)
    with pytest.raises(StorageError):  # still fresh: a second execution is refused
        svc.run(_req())
    later = phase5.service(storage, corpus.knowledge, now=phase5.NOW + timedelta(hours=2))
    out = later.run(_req())  # stale lease: reclaimed and completed under the same run ID
    assert out.run_id == row["run_id"] and out.status == "awaiting_approval"


def test_safe_terminal_failure(setup, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    storage, corpus = setup

    def boom(*a, **k):  # type: ignore[no-untyped-def]
        raise RuntimeError("secret internal detail QWXRT4821K")

    monkeypatch.setattr("groww_capstone.feedback.graph.quotes_mod.select_quotes", boom)
    out = phase5.service(storage, corpus.knowledge).run(_req())
    assert out.status == "failed" and out.error_code == "unexpected_error"
    run = storage.weekly.get(out.run_id)
    assert "secret" not in run["trace_json"] and "QWXRT4821K" not in json.dumps(dict(run))
    assert storage.weekly.themes(out.run_id) == []  # nothing partial persisted


def test_graph_is_bounded() -> None:
    assert graph_mod.MAX_PULSE_REPAIRS == 1
    assert graph_mod.recursion_limit() <= 50


def test_shared_llm_budget_and_fallback(setup) -> None:  # type: ignore[no-untyped-def]
    storage, corpus = setup
    fake = FakeProvider([LlmProviderError(), "{}", "{}"])
    client = llm_client(fake, max_requests=1)  # one shared budget for every weekly agent
    out = phase5.service(storage, corpus.knowledge, llm_factory=lambda: client).run(_req())
    assert out.status == "awaiting_approval"
    assert len(fake.requests) == 1 and out.llm_requests == 1  # budget exhausted, not exceeded
    run = storage.weekly.get(out.run_id)
    assert run["clustering_method"] == "deterministic_lexicon"
    codes = json.dumps(json.loads(run["trace_json"]))
    assert "llm_provider_unavailable" in codes and "llm_budget_exhausted" in codes
    assert "deterministic fallback" in storage.weekly.pulse(out.run_id)["body_markdown"]


def test_llm_structured_clustering_is_validated_and_counted_by_code(setup) -> None:  # type: ignore[no-untyped-def]
    storage, corpus = setup

    def propose(system, messages):  # type: ignore[no-untyped-def]
        data = json.loads(messages[0]["content"].split("\n", 1)[1])
        keys = ["kyc_help", "support_delays", "payment_failures"]
        out = []
        for i, r in enumerate(data):
            out.append({"review_id": r["review_id"], "theme_key": keys[i % 3]})
        return json.dumps({"themes": [
            {"key": "kyc_help", "label": "KYC help", "description": "KYC questions"},
            {"key": "support_delays", "label": "Support delays", "description": "Support"},
            {"key": "payment_failures", "label": "Payment failures", "description": "Payments"}],
            "assignments": out})

    fake = FakeProvider([propose, LlmProviderError()])
    client = llm_client(fake, max_requests=4)
    out = phase5.service(storage, corpus.knowledge, llm_factory=lambda: client).run(_req())
    run = storage.weekly.get(out.run_id)
    assert run["clustering_method"] == "llm_structured"
    counts = [t["review_count"] for t in storage.weekly.themes(out.run_id)]
    assert counts == [4, 4, 4]  # computed from validated assignments
    assert "model-proposed" in storage.weekly.pulse(out.run_id)["body_markdown"]


def test_independent_runs_and_unrelated_records_intact(setup, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    storage, corpus = setup
    q = InvestorQuestion(question_id=new_id("qst"), text="What is the exit load?",
                         origin=QuestionOrigin.SYNTHETIC_FIXTURE, received_at=utc_now(),
                         iso_week="2026-W49")
    storage.questions.add(q)
    reviews_before = storage.db.query("SELECT review_id, text_sha256 FROM reviews ORDER BY 1")
    phase5.import_rows(storage, tmp_path, [("2026-03-10", 1, r[2] + " Second week copy.")
                                           for r in phase5.REVIEWS[:8]], prefix="w11")
    a = phase5.service(storage, corpus.knowledge).run(_req())
    b = phase5.service(storage, corpus.knowledge).run(_req(week="2026-W11"))
    assert a.run_id != b.run_id and {a.status, b.status} <= {"awaiting_approval", "blocked"}
    assert storage.questions.get(q.question_id).status.value == "pending"
    after = storage.db.query("SELECT review_id, text_sha256 FROM reviews ORDER BY 1")
    assert {tuple(r) for r in reviews_before} <= {tuple(r) for r in after}
    assert len(after) == len(reviews_before) + 8


def test_pending_explainers_are_not_reusable_by_the_investor_loop(setup) -> None:  # type: ignore[no-untyped-def]
    storage, corpus = setup
    out = phase5.service(storage, corpus.knowledge).run(_req())
    assert out.explainer_outcome == "completed"
    assert SqliteCanonicalExplainerLookup(storage.db).find_approved("general.kyc") is None


def test_pulse_and_blocked_explainer_are_independent(tmp_path: Path, storage: Storage) -> None:
    corpus = phase5.build_corpus(tmp_path, storage)
    rows = [r for r in phase5.REVIEWS if "KYC" not in r[2]] + [
        ("2026-03-08", 1, "They didn't allow me to withdraw my money and the withdrawal was "
                          "delayed for days."),
        ("2026-03-08", 2, "Withdrawal is delayed every Saturday and I cannot withdraw after the "
                          "market closes."),
    ]
    phase5.import_rows(storage, tmp_path, rows)
    out = phase5.service(storage, corpus.knowledge).run(_req())
    assert out.status == "awaiting_approval" and out.pulse_outcome == "completed"
    assert out.explainer_outcome == "blocked"
    o = storage.weekly.explainer_outcome(out.run_id)
    assert "no_registered_source_for_trading_withdrawals" in o["reason_codes"]
    assert storage.weekly.list_explainers() == []
