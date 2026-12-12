"""Phase 8: read models and UI safety helpers (no Streamlit runtime, no network)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from groww_capstone.config import load_settings
from groww_capstone.ui import readmodels as rm
from groww_capstone.ui.components import md_escape


def _health(settings, **kw):  # type: ignore[no-untyped-def]
    base = {"database_ok": True, "schema_version": 6, "index_chunks": 10, "index_error": None,
            "operator_count": 0}
    base.update(kw)
    return {i.name: i for i in rm.integration_health(settings, **base)}


def test_health_never_claims_live_verification_from_configuration(clean_env: Path) -> None:
    s = load_settings(groq_api_key="gsk_synthetic_value_123", mcp_endpoint="https://x.invalid/",
                      mcp_bearer_token="synthetic-token-12345", external_action_mode="live",
                      google_docs_document_id="DOC" + "y" * 30,
                      gmail_draft_recipients="someone@example.com")
    items = _health(s, operator_count=2)
    assert all(i.state is not rm.HealthState.LIVE_VERIFIED for i in items.values())
    assert items["Groq LLM"].state is rm.HealthState.CONFIGURED_UNVERIFIED
    assert items["MCP (Google Workspace)"].state is rm.HealthState.CONFIGURED_UNVERIFIED
    assert items["Groq LLM"].tone == "warning"  # never the green success tone
    # Phase 11: the scheduler is implemented; without persisted evidence it is never verified
    assert items["Weekly scheduler"].state is rm.HealthState.OFFLINE_TESTED
    assert "Not implemented" not in items["Weekly scheduler"].label
    blob = " ".join(i.detail for i in items.values())
    assert "gsk_synthetic_value_123" not in blob and "synthetic-token-12345" not in blob


def test_health_states_for_missing_configuration(clean_env: Path) -> None:
    items = _health(load_settings(), index_chunks=None, index_error="Index not built")
    assert items["Knowledge index"].state is rm.HealthState.FAILED
    assert items["Groq LLM"].state is rm.HealthState.NOT_CONFIGURED
    assert items["Operator authentication"].state is rm.HealthState.NOT_CONFIGURED
    assert items["External execution"].state is rm.HealthState.DISABLED


def test_md_escape_neutralises_markdown_links_html_and_latex() -> None:
    raw = "[click](https://evil.invalid) <b>x</b> $x^2$ :red[alert] **bold** ![i](u)"
    import re

    out = md_escape(raw)
    assert not re.search(r"(?<!\\)[\[\]()<>$*!:^]", out)  # every special character escaped
    assert "click" in out and "evil" in out and "\n" not in md_escape("a\nb")


def test_answer_mode_uses_persisted_fields_only() -> None:
    assert rm.answer_mode(None) is None
    assert rm.answer_mode({"generation": "canonical_reuse", "kind": "factual"}) == \
        "canonical_reuse"
    assert rm.answer_mode({"generation": "rag_agent", "kind": "factual"}) == "rag_agent"
    for kind in ("refusal", "clarification", "insufficient_evidence"):
        assert rm.answer_mode({"generation": "code", "kind": kind}) == kind


def test_execution_path_shows_only_recorded_stages() -> None:
    trace = [{"stage": "intake", "decision": "accepted"},
             {"stage": "orchestrate", "decision": "route_refusal", "codes": ["advice"]},
             {"stage": "refuse", "decision": "refused"}, {"stage": "finalize", "decision": "ok"}]
    steps = rm.execution_path(trace)
    assert [s["agent"] for s in steps] == ["Intake", "Orchestrator", "Orchestrator (refusal)",
                                           "Awaiting Human Review"]
    assert "Agentic RAG" not in {s["agent"] for s in steps}
    assert rm.execution_path([]) == []


def test_explainer_lifecycle_pending_is_never_reusable_and_superseded_wins() -> None:
    e = {"revision": 1, "status": "in_review", "reuse_eligibility": "explainer_not_approved"}
    assert rm.explainer_lifecycle(e, 1) == "pending"
    assert rm.explainer_lifecycle(e, 2) == "superseded"
    approved = {"revision": 2, "status": "approved", "reuse_eligibility": "source_stale"}
    assert rm.explainer_lifecycle(approved, 2) == "stale"
    approved["reuse_eligibility"] = "eligible"
    assert rm.explainer_lifecycle(approved, 2) == "approved"


def test_eval_rows_report_unavailable_for_missing_files(tmp_path: Path) -> None:
    rows = rm.eval_topic_rows(tmp_path)
    assert rows and all(r["result"] == "unavailable" for r in rows)
    (tmp_path / "investor_fresh_v1.json").write_text(json.dumps(
        {"metrics": {"routing_correct": {"n": 4, "passed": 3, "rate": 0.75}}}), encoding="utf-8")
    rows = {r["evaluation"]: r["result"] for r in rm.eval_topic_rows(tmp_path)}
    assert rows["Investor routing"] == "3/4 (75.0%)"
    assert rows["Citation correctness"] == "unavailable"


def test_eval_catalogue_points_at_existing_result_files() -> None:
    missing = [e.file for e in rm.EVAL_CATALOG if not (rm.RESULTS_DIR / e.file).is_file()]
    assert missing == []
    assert {e.split for e in rm.EVAL_CATALOG} <= {"development", "holdout", "regression",
                                                  "demonstration", "smoke",
                                                  "live"}  # Phase 8.1 genuine live MCP evidence


def test_metric_rows_keep_exact_counts() -> None:
    rows = rm.metric_rows({"metrics": {"a": {"n": 10, "passed": 9, "rate": 0.9},
                                       "dist": {"1": 3}, "count": 4}})
    assert {"metric": "a", "value": "9/10 (90.0%)"} in rows
    assert {"metric": "count", "value": "4"} in rows
    assert all(r["metric"] != "dist" for r in rows)


@pytest.mark.parametrize("content,expected", [('{"label": "demo"}', {"label": "demo"}),
                                              ("not json", None)])
def test_demo_marker(clean_env: Path, content: str, expected: dict | None) -> None:
    s = load_settings()
    assert rm.demo_marker(s) is None
    db = Path(str(s.resolved_database_url).removeprefix("sqlite:///"))
    db.parent.mkdir(parents=True, exist_ok=True)
    db.with_name(db.name + rm.DEMO_MARKER_SUFFIX).write_text(content, encoding="utf-8")
    marker = rm.demo_marker(s)
    if expected is None:
        assert marker is not None and "unreadable" in marker["label"]
    else:
        assert marker == expected
