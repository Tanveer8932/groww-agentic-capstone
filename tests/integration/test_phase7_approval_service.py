"""Phase 7: production approval service — lifecycle, authentication, edits, edit correctness
(Scenarios A-D) and canonical publication/reuse.

All approvals here are TEST approvals by authenticated *test operators* (``test-operator:``) in a
temporary database; SYNTHETIC questions and corpus; no external action."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fixtures.phase7 import Approvals, build_approvals, table_digest

from groww_capstone.approvals.auth import OperatorAuthenticator
from groww_capstone.approvals.service import ApprovalService
from groww_capstone.approvals.validation import EditRejected
from groww_capstone.errors import ApprovalError
from groww_capstone.investor.drafts import customer_text
from groww_capstone.models.common import count_sentences, find_urls
from groww_capstone.models.enums import TargetType
from groww_capstone.storage.repositories import Storage

R, P, E = TargetType.REPLY_DRAFT, TargetType.WEEKLY_PULSE, TargetType.CANONICAL_EXPLAINER
NEW_Q = "What documents must be provided to complete KYC?"
EXTRA = "KYC is a mandatory one-time process to invest in mutual funds through a registered KYC agency."
UNRELATED = ("reviews", "review_imports", "investor_questions", "weekly_runs", "themes",
             "weekly_explainer_topics", "question_group_results", "sources", "source_revisions")


@pytest.fixture
def ap(tmp_path: Path, storage: Storage) -> Approvals:
    return build_approvals(tmp_path, storage)


def _drafts(ap: Approvals) -> list[str]:
    return [r["draft_id"] for r in ap.storage.db.query(
        "SELECT draft_id FROM reply_drafts ORDER BY created_at, draft_id")]


def _codes(exc: pytest.ExceptionInfo[BaseException]) -> list[str]:
    return getattr(exc.value, "codes", [])


def _state(ap: Approvals, exclude: tuple[str, ...] = ()) -> dict[str, list[tuple[object, ...]]]:
    tables = (*UNRELATED, "reply_drafts", "reply_draft_revisions", "weekly_pulses",
              "canonical_explainers", "approval_records", "external_executions")
    return {t: table_digest(ap.storage, t) for t in tables if t not in exclude}


# ================================================================== authentication / authorization
def test_pending_queue_lists_all_three_artifact_types(ap: Approvals) -> None:
    kinds = {s.target_type for s in ap.service.list_pending(ap.login())}
    assert kinds == {R, P, E}


def test_unauthenticated_and_forged_identities_are_refused(ap: Approvals) -> None:
    with pytest.raises(ApprovalError) as exc:
        ap.service.preview("alice", P, ap.run_id)  # type: ignore[arg-type]
    assert _codes(exc) == ["unauthenticated"]
    op = ap.login()
    ap.auth.logout(ap.auth.login("alice", "alice-test-password-1"))
    ap.storage.db.execute("UPDATE operator_sessions SET revoked_at = '2026-01-01T00:00:00Z'"
                          " WHERE session_id = ?", (op.session_id,))
    with pytest.raises(ApprovalError):
        ap.service.preview(op, P, ap.run_id)


def test_test_operators_refused_by_production_service(ap: Approvals) -> None:
    op = ap.login()
    for svc in (ApprovalService(ap.storage, ap.auth),  # default: no test operators
                ApprovalService(ap.storage, ap.auth, allow_test_operators=True, production=True)):
        with pytest.raises(ApprovalError) as exc:
            svc.preview(op, P, ap.run_id)
        assert _codes(exc) == ["test_operator_not_allowed"]


def test_unconfigured_operator_cannot_sign_in(ap: Approvals) -> None:
    empty = OperatorAuthenticator(ap.storage.db, {})
    with pytest.raises(ApprovalError):
        empty.login("alice", "alice-test-password-1")


# ================================================================== approval lifecycle
def test_preview_opens_one_pending_request_bound_to_revision_and_hash(ap: Approvals) -> None:
    op = ap.login()
    p1 = ap.service.preview(op, P, ap.run_id)
    p2 = ap.service.preview(op, P, ap.run_id)
    assert p1.approval_id == p2.approval_id and p1.approvable and p1.diff is None
    rec = ap.storage.db.query("SELECT * FROM approval_records WHERE approval_id = ?",
                              (p1.approval_id,))[0]
    assert (rec["status"], rec["content_revision"], rec["content_sha256"]) == (
        "pending", 1, p1.snapshot.content_sha256)
    assert rec["approver_id"] is None and rec["requested_by"] == "test-operator:alice"


def test_approve_binds_exact_target_revision_hash_operator_time(ap: Approvals) -> None:
    op = ap.login()
    aid = ap.approve(op, P, ap.run_id)
    rec = ap.storage.db.query("SELECT * FROM approval_records WHERE approval_id = ?", (aid,))[0]
    pulse = ap.storage.weekly.pulse(ap.run_id)
    assert rec["status"] == "approved" and rec["approval_kind"] == "content_approval"
    assert (rec["target_type"], rec["target_id"], rec["content_revision"]) == (
        "weekly_pulse", ap.run_id, 1)
    assert rec["content_sha256"] == pulse["content_sha256"] and pulse["status"] == (
        "content_approved")
    assert rec["approver_id"] == "test-operator:alice" and rec["approver_kind"] == "test_operator"
    assert rec["decided_at"] and rec["decided_via"] == "approval_service:v1"
    assert rec["decision_session_id"] == op.session_id
    with pytest.raises(sqlite3.IntegrityError):  # the decision cannot be rewritten
        ap.storage.db.execute("UPDATE approval_records SET approver_id = 'operator:mallory'"
                              " WHERE approval_id = ?", (aid,))


@pytest.mark.parametrize("bad", ["revision", "sha", "approval_id", "other_target"])
def test_stale_or_mismatched_approval_is_refused(ap: Approvals, bad: str) -> None:
    op = ap.login()
    p = ap.service.preview(op, P, ap.run_id)
    e = ap.service.preview(op, E, ap.explainer_id)
    kw = {"approval_id": p.approval_id, "expected_revision": 1,
          "expected_sha256": p.snapshot.content_sha256}
    if bad == "revision":
        kw["expected_revision"] = 2
    elif bad == "sha":
        kw["expected_sha256"] = "0" * 64
    elif bad == "approval_id":
        kw["approval_id"] = "apr_doesnotexistanywhere"
    else:
        kw["approval_id"] = e.approval_id
    with pytest.raises(ApprovalError):
        ap.service.approve(op, P, ap.run_id, **kw)  # type: ignore[arg-type]
    assert ap.storage.weekly.pulse(ap.run_id)["status"] == "in_review"


def test_expired_request_is_refused_and_replaced(ap: Approvals) -> None:
    op = ap.login()
    p = ap.service.preview(op, P, ap.run_id)
    ap.storage.db.execute("DROP TRIGGER trg_approval_binding_v6_immutable")  # simulate time only
    ap.storage.db.execute("UPDATE approval_records SET expires_at = '2020-01-01T00:00:00Z'"
                          " WHERE approval_id = ?", (p.approval_id,))
    with pytest.raises(ApprovalError) as exc:
        ap.service.approve(op, P, ap.run_id, approval_id=p.approval_id, expected_revision=1,
                           expected_sha256=p.snapshot.content_sha256)
    assert _codes(exc) == ["approval_request_expired"]
    p2 = ap.service.preview(op, P, ap.run_id)
    assert p2.approval_id != p.approval_id
    old = ap.storage.db.query("SELECT status, invalidation_reason FROM approval_records WHERE"
                              " approval_id = ?", (p.approval_id,))[0]
    assert tuple(old) == ("invalidated", "expired")


def test_reject_requires_reason_and_is_final(ap: Approvals) -> None:
    op = ap.login()
    a, _ = _drafts(ap)[:2]
    p = ap.service.preview(op, R, a)
    with pytest.raises(ApprovalError):
        ap.service.reject(op, R, a, approval_id=p.approval_id, expected_revision=1,
                          expected_sha256=p.snapshot.content_sha256, reason_code="because")
    ap.service.reject(op, R, a, approval_id=p.approval_id, expected_revision=1,
                      expected_sha256=p.snapshot.content_sha256, reason_code="tone")
    rec = ap.storage.db.query("SELECT status, decision_reason FROM approval_records WHERE"
                              " approval_id = ?", (p.approval_id,))[0]
    assert tuple(rec) == ("rejected", "tone")
    with pytest.raises(ApprovalError):  # invalid transition: rejected -> approved
        ap.service.approve(op, R, a, approval_id=p.approval_id, expected_revision=1,
                           expected_sha256=p.snapshot.content_sha256)
    with pytest.raises(ApprovalError):  # rejected replies cannot be edited (final)
        ap.service.edit_reply(op, a, "Document Submission: You need to provide proof of"
                              " identity.", expected_revision=1)
    with pytest.raises(sqlite3.IntegrityError):  # and the DB enforces it too
        ap.storage.db.execute("UPDATE reply_drafts SET status = 'content_approved' WHERE"
                              " draft_id = ?", (a,))


def test_double_approval_and_approved_reply_cannot_be_overwritten(ap: Approvals) -> None:
    op = ap.login()
    a = _drafts(ap)[0]
    p = ap.service.preview(op, R, a)
    ap.service.approve(op, R, a, approval_id=p.approval_id, expected_revision=1,
                       expected_sha256=p.snapshot.content_sha256)
    with pytest.raises(ApprovalError):
        ap.service.approve(op, R, a, approval_id=p.approval_id, expected_revision=1,
                           expected_sha256=p.snapshot.content_sha256)
    with pytest.raises(ApprovalError) as exc:
        ap.service.edit_reply(op, a, p.snapshot.meta["body"] + " " + EXTRA, expected_revision=1)
    assert _codes(exc) == ["not_editable_content_approved"]
    assert ap.storage.db.query("SELECT q.status FROM investor_questions q JOIN reply_drafts d"
                               " USING (question_id) WHERE d.draft_id = ?", (a,))[0][0] == (
        "approved")


def test_withdraw_invalidates_and_cascades(ap: Approvals) -> None:
    op = ap.login()
    aid = ap.approve(op, E, ap.explainer_id)
    ap.service.withdraw(op, aid, "source_changed")
    row = ap.storage.db.query("SELECT status, invalidation_reason FROM approval_records WHERE"
                              " approval_id = ?", (aid,))[0]
    assert tuple(row) == ("invalidated", "source_changed")
    assert ap.storage.weekly.explainer(ap.explainer_id, 1)["status"] == "in_review"


# ================================================================== human edits
def test_valid_factual_edit_creates_revision_and_rereviews(ap: Approvals) -> None:
    op = ap.login()
    a = _drafts(ap)[0]
    p = ap.service.preview(op, R, a)
    out = ap.service.edit_reply(op, a, p.snapshot.meta["body"] + " " + EXTRA, expected_revision=1)
    assert (out.from_revision, out.to_revision, out.invalidated_approvals) == (1, 2, 1)
    assert out.before_sha256 != out.after_sha256 and "+" in out.diff
    snap = ap.service.preview(op, R, a).snapshot
    assert snap.revision == 2 and snap.author == "human" and snap.integrity_ok
    assert snap.reviewer_verdict == "pass" and snap.status == "in_review"
    assert len(find_urls(snap.content)) == 1 and count_sentences(snap.meta["body"]) == 2
    claims = ap.storage.db.query("SELECT COUNT(*) FROM draft_claim_evidence WHERE draft_id = ?"
                                 " AND revision = 2", (a,))[0][0]
    assert claims == 2
    old = ap.storage.db.query("SELECT status, invalidation_reason FROM approval_records WHERE"
                              " approval_id = ?", (p.approval_id,))[0]
    assert tuple(old) == ("invalidated", "new_content_revision")
    assert len(ap.service.revisions(R, a)) == 2  # revision 1 preserved for audit
    edit = ap.service.edits_for(R, a)[0]
    assert edit["editor_id"] == "test-operator:alice" and edit["to_revision"] == 2


@pytest.mark.parametrize(("body", "code"), [
    ("You only need a selfie to complete KYC with the agency online.",
     "sentence_not_grounded_in_cited_source"),
    ("Document Submission: You need to provide proof of identity. My PAN is ABCPE1234F.",
     "privacy_sensitive_content"),
    ("Document Submission: You need to provide proof of identity and proof of address to"
     " complete KYC. See https://example.com/kyc for more.", "link_in_body"),
    ("A. One sentence here. Two sentences here. Three sentences here. Four sentences here.",
     "too_many_sentences"),
])
def test_unsafe_or_ungrounded_reply_edits_are_rejected(ap: Approvals, body: str, code: str
                                                       ) -> None:
    op = ap.login()
    a = _drafts(ap)[0]
    before = _state(ap)
    with pytest.raises(EditRejected) as exc:
        ap.service.edit_reply(op, a, body, expected_revision=1)
    assert code in exc.value.codes
    assert _state(ap) == before  # nothing persisted
    assert "ABCPE1234F" not in str(exc.value)


def test_pulse_edit_only_changes_action_wording(ap: Approvals) -> None:
    op = ap.login()
    body = ap.storage.weekly.pulse(ap.run_id)["body_markdown"]
    edited = body.replace("1. Improve KYC and PAN-update document guidance",
                          "1. Clarify KYC and PAN-update document guidance")
    assert edited != body
    out = ap.service.edit_pulse(op, ap.run_id, edited, expected_revision=1)
    assert out.to_revision == 2
    new = ap.storage.weekly.pulse(ap.run_id)
    assert new["author"] == "human" and new["edited_by"] == "test-operator:alice"
    assert len(ap.storage.weekly.quotes(new["pulse_id"])) == 3
    acts = ap.storage.weekly.actions(new["pulse_id"])
    assert len(acts) == 3 and acts[0]["idea_text"].startswith("Clarify KYC")
    old = ap.storage.db.query("SELECT status, body_markdown FROM weekly_pulses WHERE run_id = ?"
                              " AND revision = 1", (ap.run_id,))[0]
    assert old["status"] == "superseded" and old["body_markdown"] == body


@pytest.mark.parametrize(("change", "code"), [
    (lambda b: b.replace(": 3 reviews", ": 9 reviews", 1), "protected_pulse_content_changed"),
    (lambda b: b.replace("2026-W10", "2026-W11", 1), "protected_pulse_content_changed"),
    (lambda b: b.replace("- \"The KYC", "- \"Totally invented quote. The KYC"),
     "protected_pulse_content_changed"),
    (lambda b: b.replace("KYC documents (general): 5", "KYC documents (general): 50"),
     "protected_pulse_content_changed"),
    (lambda b: b.replace("1. Improve KYC", "1. Guaranteed 40% faster KYC; improve KYC"),
     "unsupported_number"),
    (lambda b: b.replace("3. Add clearer", "4. Add clearer"), "pulse_action_count"),
    (lambda b: b + "\n" + " ".join(["word"] * 120), "pulse_word_limit"),
    (lambda b: b.replace("1. Improve KYC", "1. Email ops at someone@example.org and improve"
                         " KYC"), "privacy_sensitive_content"),
])
def test_invalid_pulse_edits_are_rejected(ap: Approvals, change, code: str) -> None:  # type: ignore[no-untyped-def]
    op = ap.login()
    body = ap.storage.weekly.pulse(ap.run_id)["body_markdown"]
    with pytest.raises(EditRejected) as exc:
        ap.service.edit_pulse(op, ap.run_id, change(body), expected_revision=1)
    assert code in exc.value.codes
    assert ap.storage.weekly.pulse(ap.run_id)["revision"] == 1


def _bullet_sources(ap: Approvals) -> list[str]:
    return [r["source_id"] for r in ap.storage.db.query(
        "SELECT source_id FROM explainer_claims WHERE explainer_id = ? AND revision = 1"
        " ORDER BY bullet_index", (ap.explainer_id,))]


def test_explainer_edit_requires_claim_evidence_for_every_bullet(ap: Approvals) -> None:
    op = ap.login()
    bullets = json.loads(ap.storage.weekly.explainer(ap.explainer_id, 1)["bullets_json"])
    sources = _bullet_sources(ap)
    drop = next(i for i, s in enumerate(sources) if sources.count(s) > 1)
    kept = [b for i, b in enumerate(bullets) if i != drop]
    out = ap.service.edit_explainer(op, ap.explainer_id, kept, expected_revision=1)
    row = ap.storage.weekly.explainer(ap.explainer_id, 2)
    assert out.to_revision == 2 and row["bullet_count"] == len(kept) and row["author"] == "human"
    assert len(ap.storage.weekly.explainer_sources(ap.explainer_id, 2)) == 2
    assert len(ap.storage.weekly.explainer_claims(ap.explainer_id, 2)) == len(kept)
    for bad, code in (
            ([*kept, "Only a selfie is needed to complete KYC with any agency."],
             "bullet_not_grounded_in_sources"),
            ([*kept, "You should complete KYC because it is the best investment step."],
             "advice_language"),
            ([b for b, s in zip(bullets, sources, strict=True) if s == sources[0]],
             "citation_not_supported_by_any_bullet"),
            (kept * 3, "duplicate_bullet")):
        with pytest.raises(EditRejected) as exc:
            ap.service.edit_explainer(op, ap.explainer_id, bad, expected_revision=2)
        assert code in exc.value.codes


# ================================================================== edit correctness (A-D)
def test_scenario_a_editing_draft_a_leaves_everything_else_unchanged(ap: Approvals) -> None:
    op = ap.login()
    a, b = _drafts(ap)[:2]
    ap.service.preview(op, R, b)  # draft B has its own pending request
    pa = ap.service.preview(op, R, a)
    before = _state(ap)
    ap.service.edit_reply(op, a, pa.snapshot.meta["body"] + " " + EXTRA, expected_revision=1)
    after = _state(ap)
    for t in UNRELATED:
        if t != "investor_questions":
            assert after[t] == before[t], t
    assert after["investor_questions"] == before["investor_questions"]
    others = lambda rows: [r for r in rows if a not in r]  # noqa: E731
    assert others(after["reply_drafts"]) == others(before["reply_drafts"])
    assert others(after["reply_draft_revisions"]) == others(before["reply_draft_revisions"])
    assert others(after["approval_records"]) == others(before["approval_records"])
    assert after["weekly_pulses"] == before["weekly_pulses"]
    assert after["canonical_explainers"] == before["canonical_explainers"]


def test_scenario_b_approving_draft_a_changes_only_draft_a(ap: Approvals) -> None:
    op = ap.login()
    a, b = _drafts(ap)[:2]
    pb = ap.service.preview(op, R, b)
    pa = ap.service.preview(op, R, a)
    before = _state(ap)
    ap.service.approve(op, R, a, approval_id=pa.approval_id, expected_revision=1,
                       expected_sha256=pa.snapshot.content_sha256)
    after = _state(ap)
    qa = ap.storage.db.query("SELECT question_id FROM reply_drafts WHERE draft_id = ?", (a,))[0][0]
    others = lambda rows, key: [r for r in rows if key not in r]  # noqa: E731
    assert others(after["reply_drafts"], a) == others(before["reply_drafts"], a)
    assert others(after["investor_questions"], qa) == others(before["investor_questions"], qa)
    assert others(after["approval_records"], pa.approval_id) == others(
        before["approval_records"], pa.approval_id)
    assert after["reply_draft_revisions"] == before["reply_draft_revisions"]
    for t in ("weekly_pulses", "canonical_explainers", "external_executions", "reviews",
              "weekly_runs"):
        assert after[t] == before[t], t
    assert ap.service.preview(op, R, b).snapshot.status == "in_review"
    assert ap.storage.db.query("SELECT status FROM approval_records WHERE approval_id = ?",
                               (pb.approval_id,))[0][0] == "pending"
    assert ap.server.requests == []  # no external delivery


def test_scenario_c_rejecting_draft_b_changes_only_draft_b(ap: Approvals) -> None:
    op = ap.login()
    a, b = _drafts(ap)[:2]
    ap.service.preview(op, R, a)
    pb = ap.service.preview(op, R, b)
    before = _state(ap)
    ap.service.reject(op, R, b, approval_id=pb.approval_id, expected_revision=1,
                      expected_sha256=pb.snapshot.content_sha256, reason_code="incomplete")
    after = _state(ap)
    qb = ap.storage.db.query("SELECT question_id FROM reply_drafts WHERE draft_id = ?", (b,))[0][0]
    others = lambda rows, key: [r for r in rows if key not in r]  # noqa: E731
    assert others(after["reply_drafts"], b) == others(before["reply_drafts"], b)
    assert others(after["investor_questions"], qb) == others(before["investor_questions"], qb)
    assert others(after["approval_records"], pb.approval_id) == others(
        before["approval_records"], pb.approval_id)
    for t in ("reply_draft_revisions", "weekly_pulses", "canonical_explainers",
              "external_executions"):
        assert after[t] == before[t], t
    assert ap.server.requests == []


def test_scenario_d_editing_an_approved_pulse(ap: Approvals) -> None:
    from groww_capstone.models.enums import ActionType

    op = ap.login()
    content_aid = ap.approve(op, P, ap.run_id)
    pv = ap.gateway.preview(op, ap.run_id, ActionType.GOOGLE_DOCS_APPEND)
    auth_id = ap.gateway.authorize(op, ap.run_id, ActionType.GOOGLE_DOCS_APPEND,
                                   expected_payload_sha256=pv.payload.payload_sha256)
    first = ap.gateway.execute(op, auth_id, mode="live")  # mocked delivery
    assert first.status == "succeeded"
    executions_before = table_digest(ap.storage, "external_executions")
    gm = ap.gateway.preview(op, ap.run_id, ActionType.GMAIL_CREATE_DRAFT)
    gmail_id = ap.gateway.authorize(op, ap.run_id, ActionType.GMAIL_CREATE_DRAFT,
                                    expected_payload_sha256=gm.payload.payload_sha256)
    body = ap.storage.weekly.pulse(ap.run_id)["body_markdown"]
    out = ap.service.edit_pulse(op, ap.run_id, body.replace("1. Improve", "1. Strengthen"),
                                expected_revision=1)
    assert out.to_revision == 2
    status = dict(ap.storage.db.query(
        "SELECT approval_id, status FROM approval_records WHERE approval_id IN (?,?,?)",
        (content_aid, auth_id, gmail_id)))
    assert status == {content_aid: "invalidated", auth_id: "consumed", gmail_id: "invalidated"}
    with pytest.raises(ApprovalError):  # the old Gmail authorization cannot authorize new content
        ap.gateway.execute(op, gmail_id, mode="live")
    assert table_digest(ap.storage, "external_executions") == executions_before  # history intact
    new = ap.gateway.preview(op, ap.run_id, ActionType.GMAIL_CREATE_DRAFT)
    assert "content_approval_missing" in new.blockers


# ================================================================== canonical publication / reuse
def test_production_canonical_reuse_through_the_approval_service(ap: Approvals) -> None:
    op = ap.login()
    lp = ap.loops
    blocked = lp.ask(NEW_Q)
    log = ap.storage.question_frequency.reuse_history(question_id=blocked)[0]
    assert log["reason_code"] == "explainer_pending"
    ap.approve(op, E, ap.explainer_id)
    before = lp.spy.calls
    qid = lp.ask(NEW_Q + " ")
    assert lp.spy.calls - before == 0  # zero fresh hybrid retrieval calls
    v = ap.storage.investor_queue.draft_for_question(qid)
    text = customer_text(v)
    assert v["generation"] == "canonical_reuse" and len(find_urls(text)) == 1
    assert v["citation_url"].startswith("https://learn.example-regulator.test/")
    assert v["reviewer_verdict"] == "pass" and v["status"] == "in_review"  # awaits its own approval
    log = ap.storage.question_frequency.reuse_history(question_id=qid)[0]
    assert (log["decision"], log["fresh_retrievals"]) == ("accepted", 0)


def test_test_operator_approval_refused_by_production_reuse(ap: Approvals) -> None:
    from groww_capstone.rag.canonical_reuse import SqliteCanonicalReuse
    from fixtures.phase7 import evidence_env

    ap.approve(ap.login(), E, ap.explainer_id)
    row = ap.storage.weekly.explainer(ap.explainer_id, 1)
    env = evidence_env(ap.loops).reuse_env()
    assert SqliteCanonicalReuse(ap.storage.db)._record(row, env) == "fixture_approval_not_allowed"
    assert isinstance(SqliteCanonicalReuse(ap.storage.db, allow_fixture_approvals=True)._record(
        row, env), tuple)


def test_sql_shortcut_approval_is_not_reusable(ap: Approvals) -> None:
    from fixtures.phase6 import approve_fixture
    from groww_capstone.rag.canonical_reuse import SqliteCanonicalReuse
    from fixtures.phase7 import evidence_env

    approve_fixture(ap.storage, ap.explainer_id, approver="operator:mallory")
    row = ap.storage.weekly.explainer(ap.explainer_id, 1)
    assert SqliteCanonicalReuse(ap.storage.db)._record(
        row, evidence_env(ap.loops).reuse_env()) == "approval_not_from_approval_service"


def test_edited_explainer_requires_new_approval_before_reuse(ap: Approvals) -> None:
    op = ap.login()
    lp = ap.loops
    ap.approve(op, E, ap.explainer_id)
    bullets = json.loads(ap.storage.weekly.explainer(ap.explainer_id, 1)["bullets_json"])
    sources = _bullet_sources(ap)
    drop = next(i for i, s in enumerate(sources) if sources.count(s) > 1)
    ap.service.edit_explainer(op, ap.explainer_id, [b for i, b in enumerate(bullets) if i != drop],
                              expected_revision=1)
    qid = lp.ask(NEW_Q + "  ")
    assert ap.storage.question_frequency.reuse_history(question_id=qid)[0]["reason_code"] == (
        "explainer_pending")
    assert ap.storage.weekly.explainer(ap.explainer_id, 1)["status"] == "superseded"
    ap.approve(op, E, ap.explainer_id)
    qid2 = lp.ask(NEW_Q + "   ")
    log = ap.storage.question_frequency.reuse_history(question_id=qid2)[0]
    assert (log["decision"], log["explainer_revision"]) == ("accepted", 2)


def test_stale_source_blocks_explainer_approval(ap: Approvals) -> None:
    from dataclasses import replace

    from fixtures.phase7 import evidence_env

    env = evidence_env(ap.loops)
    stale = {k: {**v, "last_checked_at": "2025-01-01T00:00:00Z"} for k, v in env.source_meta.items()}
    svc = ApprovalService(ap.storage, ap.auth, allow_test_operators=True,
                          evidence=lambda: replace(env, source_meta=stale))
    p = svc.preview(ap.login(), E, ap.explainer_id)
    assert "source_stale" in p.blockers
    with pytest.raises(ApprovalError):
        svc.approve(ap.login(), E, ap.explainer_id, approval_id=p.approval_id,
                    expected_revision=1, expected_sha256=p.snapshot.content_sha256)


def test_atomic_rollback_on_failure(ap: Approvals, monkeypatch: pytest.MonkeyPatch) -> None:
    op = ap.login()
    p = ap.service.preview(op, P, ap.run_id)
    before = _state(ap)

    def boom(*a, **k):  # type: ignore[no-untyped-def]
        raise RuntimeError("simulated crash after the decision row was written")

    monkeypatch.setattr(ap.service, "_apply_status", boom)
    with pytest.raises(RuntimeError):
        ap.service.approve(op, P, ap.run_id, approval_id=p.approval_id, expected_revision=1,
                           expected_sha256=p.snapshot.content_sha256)
    assert _state(ap) == before
