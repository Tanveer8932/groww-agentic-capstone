"""Phase 8: Streamlit interface — page loading, navigation, states, and full click-through
approval / edit / rejection / separate authorization / dry-run execution via AppTest.

Everything runs offline against temporary databases with synthetic credentials, a fixture corpus
(hashing embedder), fake destinations and dry runs. ``operator:carol`` exists only in the
temporary test runtime. Nothing reaches the network.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fixtures.phase6 import KYC_DOCS_PARAPHRASES
from fixtures.phase7 import DOC_ID, RECIPIENT, Approvals, build_approvals, evidence_env

from groww_capstone.approvals.auth import hash_password
from groww_capstone.investor.runtime import KnowledgeRuntime
from groww_capstone.models.enums import TargetType
from groww_capstone.rag.canonical_reuse import APPROVAL_SERVICE_CHANNEL
from groww_capstone.storage.db import Database
from groww_capstone.storage.repositories import Storage

APP = Path(__file__).resolve().parents[2] / "app"
VIEWS = APP / "views"
PAGES = {"overview.py": "Overview", "investor_queue.py": "Investor Queue",
         "weekly_pulse.py": "Weekly Pulse", "canonical_library.py": "Canonical Library",
         "approval_center.py": "Approval Center", "official_sources.py": "Official Sources",
         "evaluations.py": "Evaluations", "settings.py": "Settings"}
PW = "carol-ui-password-1"
SECRETS = {"GROQ_API_KEY": "gsk_synthetic_secret_value_0123456789abcdef",
           "MCP_BEARER_TOKEN": "synthetic-bearer-token-value-987654321",
           "MCP_ENDPOINT": "https://mcp.synthetic.invalid/"}


def _at(page: str, timeout: int = 180):  # type: ignore[no-untyped-def]
    from streamlit.testing.v1 import AppTest

    return AppTest.from_file(str(VIEWS / page), default_timeout=timeout)


def rendered(at: Any) -> str:
    """Every rendered string an end user could see, including widget values and tables."""
    parts: list[str] = []
    for group in ("title", "subheader", "header", "markdown", "caption", "code", "text", "info",
                  "warning", "error", "success", "exception"):
        parts += [str(e.value) for e in getattr(at, group)]
    parts += [f"{m.label} {m.value}" for m in at.metric]
    parts += [e.value.to_string() for e in at.dataframe]
    parts += [str(w.value) for w in (*at.text_input, *at.text_area, *at.selectbox)]
    parts += [str(t.label) for t in at.tabs] + [str(b.label) for b in at.button]
    return "\n".join(parts)


@pytest.fixture
def operator_env(clean_env: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OPERATOR_ACCOUNTS", f"carol:{hash_password(PW, iterations=100_000)}")
    monkeypatch.setenv("EXTERNAL_ACTION_MODE", "dry_run")
    monkeypatch.setenv("GOOGLE_DOCS_DOCUMENT_ID", DOC_ID)
    monkeypatch.setenv("GMAIL_DRAFT_RECIPIENTS", RECIPIENT)
    return clean_env


@pytest.fixture
def loaded(operator_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Approvals:
    """Runtime DB with the Phase 7 scenario; pages see the fixture corpus as their knowledge."""
    import streamlit as st

    from groww_capstone.ui import runtime as ui_runtime

    db = Database(operator_env / "capstone.db")
    db.migrate()
    ap = build_approvals(tmp_path / "w", Storage(db))
    c = ap.loops.corpus
    kn = KnowledgeRuntime(c.registry, c.index, c.retriever)
    monkeypatch.setattr(ui_runtime, "knowledge", lambda settings: kn)
    monkeypatch.setattr(ui_runtime, "evidence", lambda settings: (lambda: evidence_env(ap.loops)))
    monkeypatch.setattr(ui_runtime, "index_status", lambda settings: (len(c.index), None, c.index))
    st.cache_resource.clear()
    return ap


def _q(ap: Approvals, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    return ap.storage.db.query(sql, params)


def signin(at: Any) -> Any:
    at.run()
    assert not at.exception
    at.text_input[0].input("carol")
    at.text_input[1].input(PW)
    next(b for b in at.button if b.label == "Sign in").click().run()
    assert not at.exception
    assert any("operator:carol" in s.value for s in at.success)
    return at


def button(at: Any, label: str, key_part: str = "") -> Any:
    return next(b for b in at.button if b.label == label and key_part in (b.key or ""))


# ================================================================== loading and navigation
@pytest.mark.parametrize("page,title", sorted(PAGES.items()))
def test_every_page_loads_on_an_empty_runtime(clean_env: Path, page: str, title: str) -> None:
    at = _at(page).run()
    assert not at.exception
    assert [t.value for t in at.title] == [title]
    text = rendered(at)
    assert "Independent educational capstone prototype" in text  # disclaimer on every page
    assert "Traceback" not in text


def test_navigation_shell_switches_between_all_pages(clean_env: Path) -> None:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP / "streamlit_app.py"), default_timeout=120).run()
    assert not at.exception and [t.value for t in at.title] == ["Overview"]
    for page, title in PAGES.items():
        at.switch_page(f"views/{page}").run()
        assert not at.exception, page
        assert [t.value for t in at.title] == [title]
    assert "Groww Support Intelligence" in " ".join(m.value for m in at.sidebar.markdown)


def test_overview_counts_are_queried_not_hardcoded(loaded: Approvals) -> None:
    at = _at("overview.py").run()
    assert not at.exception
    m = {x.label: x.value for x in at.metric}
    n_q = _q(loaded, "SELECT COUNT(*) FROM investor_questions")[0][0]
    n_hist = _q(loaded, "SELECT COUNT(*) FROM reviews WHERE dataset_kind='historical'")[0][0]
    assert m["Accepted questions"] == str(n_q) and n_q == 5
    assert m["Historical reviews"] == str(n_hist)
    assert m["Pending explainers"] == "1"
    text = rendered(at)
    assert "synthetic demonstration fixtures" in text  # synthetic questions labelled
    assert "Live verified" not in text  # nothing is live verified


# ================================================================== configuration states
def test_settings_and_health_without_groq_or_mcp(clean_env: Path) -> None:
    at = _at("settings.py").run()
    assert not at.exception
    text = rendered(at)
    assert "Not configured" in text and "Live verified" not in text
    # Phase 9: the scheduler exists, but no external trigger is configured, and the computed
    # next slot is never presented as a configured schedule
    assert "Weekly scheduling" in text and "not configured (deployment is Phase 10)" in text
    assert "none recorded" in text  # no scheduler run in a fresh database


def test_configured_integrations_are_never_shown_as_verified_and_secrets_never_render(
        clean_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("OPERATOR_ACCOUNTS", f"carol:{hash_password(PW, iterations=100_000)}")
    monkeypatch.setenv("GOOGLE_DOCS_DOCUMENT_ID", DOC_ID)
    monkeypatch.setenv("GMAIL_DRAFT_RECIPIENTS", RECIPIENT)
    for page in PAGES:
        at = _at(page).run()
        assert not at.exception, page
        text = rendered(at)
        for secret in (*SECRETS.values(), DOC_ID, RECIPIENT, "pbkdf2_sha256$"):
            assert secret not in text, (page, "secret rendered")
        if page in ("settings.py", "overview.py"):
            assert "Configured · not verified" in text and "Live verified" not in text


def test_invalid_configuration_shows_a_safe_message(clean_env: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RETRIEVAL_TOP_K", "not-a-number-secret-xyz")
    at = _at("overview.py").run()
    assert not at.exception
    assert at.error and "not-a-number-secret-xyz" not in rendered(at)


# ================================================================== investor queue
def test_queue_submission_never_echoes_identifiers(clean_env: Path) -> None:
    pan = "QWZPK" + "4821" + "M"  # synthetic PAN-shaped canary
    at = _at("investor_queue.py").run()
    at.text_area[0].input(f"My PAN is {pan}. What is the exit load of HDFC Mid Cap Fund?")
    button(at, "Submit question").click().run()
    assert not at.exception
    assert any("Question received" in s.value for s in at.success)
    shown = "\n".join(str(e.value) for g in ("markdown", "caption", "code", "text", "success",
                                             "error", "info") for e in getattr(at, g))
    assert pan not in shown
    db = sqlite3.connect(clean_env / "capstone.db")
    assert not any(pan in str(r) for r in db.execute("SELECT * FROM investor_questions"))
    db.close()


def test_queue_detail_shows_canonical_reuse_citation_and_reviewer(loaded: Approvals) -> None:
    op = loaded.login()
    loaded.approve(op, TargetType.CANONICAL_EXPLAINER, loaded.explainer_id)
    calls = loaded.loops.spy.calls
    qid = loaded.loops.ask(KYC_DOCS_PARAPHRASES[5])
    assert loaded.loops.spy.calls == calls  # zero fresh retrieval for the reuse question
    at = _at("investor_queue.py").run()
    next(s for s in at.selectbox if s.label == "Inspect question").set_value(qid).run()
    assert not at.exception
    md = " ".join(m.value for m in at.markdown)
    assert "Canonical explainer reuse" in md
    assert loaded.explainer_id in md and "fresh retrieval calls **0**" in md
    assert "](https://" in md  # official citation rendered as a link
    assert {"Customer-facing draft", "Independent reviewer", "Execution path",
            "Internal routing note"} <= {t.label for t in at.tabs}
    agents = " ".join(str(d.value.to_string()) for d in at.dataframe)
    assert "Orchestrator" in agents and "Independent Reviewer" in agents
    assert not any(w in b.label.lower() for b in at.button for w in ("approve", "reject"))


def test_queue_filters_match_metadata_only(loaded: Approvals) -> None:
    at = _at("investor_queue.py").run()
    at.text_input[0].input("no-such-topic-zzz").run()
    assert not at.exception
    assert any("No questions match" in i.value for i in at.info)
    at.text_input[0].input("kyc").run()  # topic metadata
    assert at.dataframe and len(at.dataframe[0].value) == 5


# ================================================================== weekly pulse
def test_weekly_live_mode_reports_insufficient_data(clean_env: Path) -> None:
    at = _at("weekly_pulse.py").run()
    at.segmented_control[0].set_value("live").run()
    at.checkbox(key="weekly:previous").check().run()  # the scheduler's default period
    button(at, "Run weekly analysis").click().run()
    assert not at.exception
    assert any("Insufficient data" in e.value for e in at.error)
    assert "LIVE uploaded data" in rendered(at)


def test_weekly_pulse_shows_recurring_questions_and_completed_explainer(loaded: Approvals
                                                                        ) -> None:
    at = _at("weekly_pulse.py").run()
    assert not at.exception
    text = rendered(at)
    assert "5/5" in text and "reached threshold" in text
    assert any("SYNTHETIC" in w.value for w in at.warning)
    m = {x.label: x.value for x in at.metric}
    body = loaded.storage.weekly.pulse(loaded.run_id)["body_markdown"]
    from groww_capstone.models.common import count_words

    assert m["Word count (measured)"] == f"{count_words(body)} / 250"
    assert body.strip() in [c.value.strip() for c in at.code]  # exact stored text, unshortened
    assert "Official sources (2)" in text


# ================================================================== canonical library
def test_library_filters_and_pending_is_never_reusable(loaded: Approvals) -> None:
    at = _at("canonical_library.py").run()
    assert not at.exception
    text = rendered(at)
    assert "Not reusable" in text and "Reusable now 0" in text
    state = next(m for m in at.multiselect if m.label == "Approval state")
    state.set_value(["pending"]).run()
    assert len(at.dataframe[0].value) == 1
    op = loaded.login()
    loaded.approve(op, TargetType.CANONICAL_EXPLAINER, loaded.explainer_id)
    at = _at("canonical_library.py").run()
    assert "approved" in rendered(at).lower()


# ================================================================== approval center
def test_unauthenticated_and_forged_sessions_get_no_controls(loaded: Approvals) -> None:
    at = _at("approval_center.py")
    at.session_state["operator_token"] = "forged-token-value"
    at.run()
    assert not at.exception
    assert [b.label for b in at.button] == ["Sign in"]
    assert any("expired" in w.value for w in at.warning)
    at.text_input[0].input("carol")
    at.text_input[1].input("wrong-password-value")
    button(at, "Sign in").click().run()
    assert any("authentication failed" in e.value.lower() for e in at.error)
    assert "wrong-password-value" not in "\n".join(e.value for e in at.error)


def test_click_through_approve_reject_edit_authorize_and_dry_run(loaded: Approvals) -> None:
    ap = loaded
    at = signin(_at("approval_center.py"))
    tabs = [t.label for t in at.tabs]
    for label in ("Investor replies", "Weekly pulses", "Canonical explainers",
                  "Approved artifacts", "Revision history", "Google Docs delivery",
                  "Gmail draft delivery", "Execution ledger"):
        assert label in tabs
    pulse_sha = ap.storage.weekly.pulse(ap.run_id)["content_sha256"]
    assert pulse_sha in rendered(at)  # exact hash displayed before a decision

    # 1. approve the canonical explainer (exact revision)
    button(at, "Approve this exact revision", "canonical_explainer").click().run()
    assert not at.exception
    assert any("Approved revision 1 of canonical_explainer" in s.value for s in at.success)
    row = _q(ap, "SELECT status, approver_id, decided_via FROM approval_records WHERE target_type"
                 " = 'canonical_explainer' AND status = 'approved'")[0]
    assert row["approver_id"] == "operator:carol" and row["decided_via"] == APPROVAL_SERVICE_CHANNEL

    # 2. reject one investor reply; it becomes final
    reply_key = next(b.key for b in at.button if (b.key or "").startswith("reject:reply_draft"))
    draft_id = reply_key.split(":", 2)[2]
    at.selectbox(key=f"reason:reply_draft:{draft_id}").set_value("tone")
    button(at, "Reject", reply_key).click().run()
    assert not at.exception
    assert _q(ap, "SELECT status FROM reply_drafts WHERE draft_id = ?", (draft_id,))[0][0] == \
        "rejected"
    assert not any(draft_id in (b.key or "") for b in at.button)  # no longer decidable

    # 3. edit the pulse: diff shown, revalidated, earlier request invalidated, needs approval
    body = ap.storage.weekly.pulse(ap.run_id)["body_markdown"]
    edited = body.replace("1. Improve KYC and PAN-update document guidance",
                          "1. Clarify KYC and PAN-update document guidance")
    assert edited != body
    at.text_area(key=f"body:weekly_pulse:{ap.run_id}").input(edited)
    next(b for b in at.button if b.label == "Submit edit"
         and f"weekly_pulse:{ap.run_id}" in (b.key or "")).click().run()
    assert not at.exception
    msg = " ".join(s.value for s in at.success)
    assert "Revalidation passed. Revision 2 created" in msg and "1 earlier approval(s)" in msg
    assert any(c.language == "diff" and "+1. Clarify KYC" in c.value for c in at.code)
    assert _q(ap, "SELECT status FROM approval_records WHERE target_type='weekly_pulse' AND"
                  " content_revision = 1")[0][0] == "invalidated"

    # 4. an edit that changes a verified quote is rejected by revalidation
    quote = ap.storage.weekly.quotes(ap.storage.weekly.pulse(ap.run_id)["pulse_id"])[0]
    tampered = ap.storage.weekly.pulse(ap.run_id)["body_markdown"].replace(
        quote["quote_text"], quote["quote_text"] + " extra words")
    at.text_area(key=f"body:weekly_pulse:{ap.run_id}").input(tampered)
    next(b for b in at.button if b.label == "Submit edit"
         and f"weekly_pulse:{ap.run_id}" in (b.key or "")).click().run()
    assert any(e.value.startswith("Edit rejected by revalidation") for e in at.error)
    assert ap.storage.weekly.pulse(ap.run_id)["revision"] == 2

    # 5. approve pulse revision 2
    button(at, "Approve this exact revision", "weekly_pulse").click().run()
    assert any("Approved revision 2 of weekly_pulse" in s.value for s in at.success)

    # 6. Docs authorization only; Gmail stays unauthorized (independent)
    docs_auth = button(at, "Authorize this action only", "google_docs_append")
    assert docs_auth.disabled  # confirmation checkbox not ticked yet
    at.checkbox(key="confirm:google_docs_append").check().run()
    button(at, "Authorize this action only", "google_docs_append").click().run()
    assert any("Authorized. Nothing has been executed." in s.value for s in at.success)
    auths = dict(_q(ap, "SELECT action_type, payload_sha256 FROM approval_records WHERE"
                        " approval_kind = 'action_authorization'"))
    assert list(auths) == ["google_docs_append"]
    text = rendered(at)
    assert auths["google_docs_append"] in text  # authorized payload hash == previewed hash
    assert button(at, "Execute", "gmail_create_draft").disabled

    # 7. exact preview-to-payload match: the displayed payload is the gateway payload
    from groww_capstone.delivery.payloads import build_payload
    from groww_capstone.models.enums import ActionType

    pl = build_payload(ap.storage.db, ap.settings, ap.run_id, ActionType.GOOGLE_DOCS_APPEND)
    assert pl.payload_sha256 == auths["google_docs_append"]
    assert pl.text.strip() in [c.value.strip() for c in at.code]

    # 8. destination is masked; authenticated reveal shows it only in that view
    assert DOC_ID not in rendered(at)
    at.toggle(key="reveal:google_docs_append").set_value(True).run()
    assert any(DOC_ID in c.value for c in at.code)
    state = at.session_state._state  # AppTest proxy -> SafeSessionState
    assert not any(DOC_ID in str(v) for v in state.filtered_state.values())

    # 9. dry-run execution of Docs only
    button(at, "Execute", "google_docs_append").click().run()
    assert any("Dry run recorded" in s.value for s in at.success)
    execs = [tuple(r) for r in _q(ap, "SELECT action_type, mode, status FROM external_executions")]
    assert execs == [("google_docs_append", "dry_run", "dry_run_completed")]

    # 10. Gmail separately authorized and dry-run executed
    at.checkbox(key="confirm:gmail_create_draft").check().run()
    button(at, "Authorize this action only", "gmail_create_draft").click().run()
    button(at, "Execute", "gmail_create_draft").click().run()
    execs = {tuple(r) for r in _q(ap, "SELECT action_type, mode, status FROM external_executions")}
    assert ("gmail_create_draft", "dry_run", "dry_run_completed") in execs
    assert len(ap.server.tool_calls) == 0  # no MCP call of any kind
    text = rendered(at)
    assert "draft" in text.lower() and "gmail_send_email" not in text


def test_disabled_mode_never_offers_execution(loaded: Approvals,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXTERNAL_ACTION_MODE", "disabled")
    op = loaded.login()
    loaded.approve(op, TargetType.WEEKLY_PULSE, loaded.run_id)
    at = signin(_at("approval_center.py"))
    at.checkbox(key="confirm:google_docs_append").check().run()
    button(at, "Authorize this action only", "google_docs_append").click().run()
    assert not at.exception
    assert all(b.disabled for b in at.button if b.label == "Execute")
    assert all(s.disabled for s in at.selectbox if (s.key or "").startswith("mode:"))


def test_unknown_outcome_requires_reconciliation_and_offers_no_retry(
        loaded: Approvals, monkeypatch: pytest.MonkeyPatch) -> None:
    from fixtures.phase7 import FakeMcpServer, phase7_settings

    from groww_capstone.models.enums import ActionType

    monkeypatch.setenv("EXTERNAL_ACTION_MODE", "live")
    monkeypatch.setenv("MCP_ENDPOINT", "https://mcp.synthetic.invalid/")
    monkeypatch.setenv("MCP_BEARER_TOKEN", "synthetic-token-not-real-123456")
    ap = loaded
    op = ap.login()
    ap.approve(op, TargetType.WEEKLY_PULSE, ap.run_id)
    gw = ap.gateway_for(phase7_settings("live"), FakeMcpServer(behaviour="timeout_after_dispatch"))
    pv = gw.preview(op, ap.run_id, ActionType.GOOGLE_DOCS_APPEND)
    aid = gw.authorize(op, ap.run_id, ActionType.GOOGLE_DOCS_APPEND,
                       expected_payload_sha256=pv.payload.payload_sha256)  # type: ignore[union-attr]
    assert gw.execute(op, aid, mode="live").status == "outcome_unknown"
    at = signin(_at("approval_center.py"))
    assert any("unknown outcome" in e.value for e in at.error)
    assert button(at, "Execute", "google_docs_append").disabled  # no retry control
    assert any("Reconciliation required" in e.value for e in at.error)
    next(b for b in at.button if b.label == "I confirmed nothing was written").click().run()
    assert not at.exception
    assert _q(ap, "SELECT status, reconciliation_code FROM external_executions")[0][1] == \
        "confirmed_not_written"


def test_revision_history_and_approved_artifacts_views(loaded: Approvals) -> None:
    op = loaded.login()
    body = loaded.storage.weekly.pulse(loaded.run_id)["body_markdown"]
    loaded.service.edit_pulse(op, loaded.run_id, body.replace("1. Improve", "1. Strengthen"),
                              expected_revision=1)
    loaded.approve(op, TargetType.CANONICAL_EXPLAINER, loaded.explainer_id)
    at = signin(_at("approval_center.py"))
    sel = at.selectbox(key="hist:target")
    sel.set_value(next(o for o in sel.options if o.startswith("weekly_pulse"))).run()
    assert not at.exception
    assert any(c.language == "diff" and "+1. Strengthen" in c.value for c in at.code)
    assert "test-operator:alice" in rendered(at)  # decision history shows the real approver ID


# ================================================================== evaluations and sources
def test_evaluations_page_reads_existing_results_and_marks_missing(clean_env: Path,
                                                                   monkeypatch: pytest.MonkeyPatch
                                                                   ) -> None:
    at = _at("evaluations.py").run()
    assert not at.exception
    text = rendered(at)
    assert "Phase 9" in text and "holdout" in text
    from groww_capstone.ui import readmodels as rm

    rows = {r["evaluation"]: r["result"] for r in rm.eval_topic_rows()}
    holdout = rm.load_result("phase6_grouping_holdout_v1.json")
    assert rows["Grouping holdout: incorrect splits"] == str(holdout["incorrect_splits"])
    monkeypatch.setattr(rm, "RESULTS_DIR", clean_env / "missing")
    assert all(r["result"] == "unavailable" for r in rm.eval_topic_rows(clean_env / "missing"))


def test_official_sources_page_never_fetches(clean_env: Path,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    def boom(*a: Any, **k: Any) -> None:
        raise AssertionError("network access from the sources page")

    monkeypatch.setattr(httpx.Client, "send", boom)
    at = _at("official_sources.py").run()
    assert not at.exception
    assert "groww.in/pricing" in rendered(at) and "not registered" in rendered(at)
