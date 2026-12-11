"""Domain model constraints."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from fixtures.synthetic import SYNTH_PAN, SYNTH_PHONE
from pydantic import ValidationError

from groww_capstone.models.common import count_sentences, count_words, new_id, sha256_text
from groww_capstone.models.domain import (
    ApprovalAction,
    ApprovalRecord,
    BlockedExplainer,
    CanonicalExplainer,
    EvidenceReference,
    ExecutionRecord,
    FactualReplyDraft,
    IncompleteWeeklyPulse,
    InsufficientEvidenceReply,
    InvestorQuestion,
    ProductActionIdea,
    QuestionFrequencyGroup,
    RefusalReplyDraft,
    REPLY_DRAFT_ADAPTER,
    ReviewQuote,
    ReviewRecord,
    SourceRecord,
    Theme,
    WeeklyPulse,
    WeeklyRun,
)

NOW = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
H = "a" * 64


def evidence(n: int = 1) -> EvidenceReference:
    return EvidenceReference(
        source_id=f"src-{n}",
        source_revision=1,
        official_url=f"https://docs.example-amc.test/scheme/doc-{n}.pdf",
        title=f"Synthetic scheme document {n}",
    )


# ------------------------------------------------------------------ safe text and IDs
def test_safe_text_rejects_identifiers_without_echoing() -> None:
    with pytest.raises(ValidationError) as exc:
        ReviewQuote(review_id=new_id("rev"), text=f"call {SYNTH_PHONE}")
    assert SYNTH_PHONE not in str(exc.value)
    assert ReviewQuote(review_id=new_id("rev"), text="call [PHONE] please").text


def test_ids_are_letters_only_and_unique() -> None:
    ids = {new_id("rev") for _ in range(200)}
    assert len(ids) == 200
    assert all(i.split("_", 1)[1].isalpha() for i in ids)


def test_invalid_enum_status_rejected() -> None:
    with pytest.raises(ValidationError):
        WeeklyRun(
            run_id=new_id("run"), mode="historical", iso_week="2026-W38",
            window_start=date(2026, 9, 14), window_end=date(2026, 9, 20),
            as_of_date=date(2026, 9, 20), status="published", review_count=1,
            period_label="Historical dataset — x", created_at=NOW,
        )


def test_naive_datetimes_rejected_and_aware_normalised_to_utc() -> None:
    q = dict(question_id=new_id("qst"), text="What is an exit load?", origin="synthetic_fixture",
             iso_week="2026-W49")
    with pytest.raises(ValidationError):
        InvestorQuestion(**q, received_at=datetime(2026, 12, 6, 10, 0))
    from groww_capstone.timeutils import IST

    model = InvestorQuestion(**q, received_at=datetime(2026, 12, 6, 15, 30, tzinfo=IST))
    assert model.received_at.tzinfo == UTC and model.received_at.hour == 10


# ------------------------------------------------------------------ sources
def test_source_record_validation() -> None:
    ok = SourceRecord(source_id="src-1", title="Synthetic SID", publisher="Example AMC",
                      official_url="https://docs.example-amc.test/sid.pdf",
                      category="scheme_information_document")
    assert ok.verification_status == "unverified"
    for url in ("http://docs.example-amc.test/a", "https://u:p@docs.example-amc.test/a",
                "https://docs.example-amc.test:8443/a", "https://docs.example-amc.test/a#x"):
        with pytest.raises(ValidationError):
            SourceRecord(source_id="s", title="T title", publisher="P", official_url=url,
                         category="factsheet")
    with pytest.raises(ValidationError):  # verified needs evidence
        SourceRecord(source_id="s", title="T title", publisher="Pub",
                     official_url="https://docs.example-amc.test/a", category="factsheet",
                     verification_status="verified")
    with pytest.raises(ValidationError):
        SourceRecord(source_id="s", title="T title", publisher="Pub",
                     official_url="https://docs.example-amc.test/a", category="blog")


# ------------------------------------------------------------------ reviews
def test_redacted_review_cannot_be_quote_eligible() -> None:
    base = dict(review_id=new_id("rev"), import_id=new_id("imp"), external_review_id="ext-1",
                dataset_kind="historical", text="PAN [PAN] issue", text_sha256=H, rating=1,
                review_date=date(2026, 9, 1), iso_week="2026-W36", word_count=3)
    with pytest.raises(ValidationError):
        ReviewRecord(**base, was_redacted=True, redaction_counts={"PAN": 1}, quote_eligible=True)
    assert not ReviewRecord(**base, was_redacted=True, redaction_counts={"PAN": 1},
                            quote_eligible=False).quote_eligible
    with pytest.raises(ValidationError):
        ReviewRecord(**{**base, "rating": 6}, was_redacted=False, quote_eligible=True)


# ------------------------------------------------------------------ pulse
def _themes(n: int) -> list[Theme]:
    return [Theme(theme_id=new_id("thm"), rank=i + 1, label=f"Theme {i + 1}",
                  review_ids=[new_id("rev")]) for i in range(n)]


def _pulse(**overrides):
    themes = overrides.pop("themes", _themes(3))
    base = dict(
        pulse_id=new_id("pls"), run_id=new_id("run"), revision=1, dataset_kind="historical",
        iso_week="2026-W38", period_label="Historical dataset — ISO week 2026-W38",
        themes=themes,
        quotes=[ReviewQuote(review_id=new_id("rev"), text=f"quote number {i}") for i in range(3)],
        action_ideas=[ProductActionIdea(theme_id=themes[0].theme_id, text=f"Do thing {i}")
                      for i in range(3)],
        body_markdown="Historical dataset (not current). Short synthetic pulse body.",
        created_at=NOW,
    )
    base.update(overrides)
    return WeeklyPulse(**base)


def test_completed_pulse_structure() -> None:
    pulse = _pulse()
    assert len(pulse.top_themes) == 3 and pulse.word_count <= 250


@pytest.mark.parametrize(
    "overrides",
    [
        {"themes": "six"},
        {"quotes": [ReviewQuote(review_id=new_id("rev"), text="only one quote")]},
        {"action_ideas": []},
        {"body_markdown": "Historical dataset " + "word " * 250},
        {"body_markdown": "A pulse that forgets to say the data is old."},
        {"period_label": "Week 38"},
    ],
)
def test_completed_pulse_rejects_violations(overrides) -> None:
    if overrides.get("themes") == "six":  # a 6th theme cannot even be ranked
        with pytest.raises(ValidationError):
            _pulse(themes=_themes(5) + [Theme.model_construct(
                theme_id=new_id("thm"), rank=6, label="Theme 6", review_ids=[new_id("rev")])])
        return
    with pytest.raises(ValidationError):
        _pulse(**overrides)


def test_incomplete_pulse_needs_no_quotes() -> None:
    p = IncompleteWeeklyPulse(run_id=new_id("run"), dataset_kind="historical",
                              iso_week="2026-W30", period_label="Historical dataset — W30",
                              reason="insufficient_reviews", review_count=2,
                              message="Only 2 reviews in this period; no pulse generated.")
    assert p.kind == "incomplete"


# ------------------------------------------------------------------ replies
def _reply_base(**kw):
    return dict(draft_id=new_id("dft"), question_id=new_id("qst"), revision=1, created_at=NOW, **kw)


def test_factual_reply_rules() -> None:
    ok = FactualReplyDraft(**_reply_base(body="The exit load is stated in the scheme document. "
                                              "See the source.", citation=evidence(),
                                         sources_last_updated=date(2026, 12, 1)))
    assert ok.kind == "factual"
    with pytest.raises(ValidationError):  # four sentences
        FactualReplyDraft(**_reply_base(body="One. Two. Three. Four.", citation=evidence(),
                                        sources_last_updated=date(2026, 12, 1)))
    with pytest.raises(ValidationError):  # second link
        FactualReplyDraft(**_reply_base(body="See https://other.example.test/x for more.",
                                        citation=evidence(), sources_last_updated=date(2026, 12, 1)))
    with pytest.raises(ValidationError):  # missing citation
        FactualReplyDraft(**_reply_base(body="A fact.", sources_last_updated=date(2026, 12, 1)))


def test_sentence_counter_handles_decimals_and_abbreviations() -> None:
    assert count_sentences("The ratio is 0.75% p.a. for the plan. Rs. 500 minimum applies.") == 2
    assert count_sentences("One! Two? Three.") == 3
    assert count_words("Hello, world — 2 words?") == 4


def test_reply_kinds_are_separate_types() -> None:
    adapter = REPLY_DRAFT_ADAPTER
    refusal = adapter.validate_python({**_reply_base(body="We cannot give investment advice."),
                                       "kind": "refusal", "refused_intent": "advice"})
    assert isinstance(refusal, RefusalReplyDraft)
    with pytest.raises(ValidationError):
        RefusalReplyDraft(**_reply_base(body="No.", refused_intent="factual"))
    fallback = InsufficientEvidenceReply(**_reply_base(
        body="We could not find this in the official documents we searched.",
        documents_searched=["Synthetic scheme document 1"], retrieval_attempts=3))
    assert fallback.kind == "insufficient_evidence"
    with pytest.raises(ValidationError):
        InsufficientEvidenceReply(**_reply_base(body="See https://x.example.test/a",
                                                documents_searched=[], retrieval_attempts=1))


def test_reply_body_with_pii_rejected() -> None:
    with pytest.raises(ValidationError):
        RefusalReplyDraft(**_reply_base(body=f"Your PAN {SYNTH_PAN} is linked.",
                                        refused_intent="account_specific"))


# ------------------------------------------------------------------ explainers and groups
def test_explainer_needs_exactly_two_distinct_links_and_max_six_bullets() -> None:
    base = dict(explainer_id=new_id("exp"), topic_key="exit-load", revision=1, created_at=NOW)
    ok = CanonicalExplainer(**base, bullets=["Point one here"], sources=[evidence(1), evidence(2)])
    assert len(ok.sources) == 2
    for sources in ([evidence(1)], [evidence(1), evidence(1)], [evidence(1), evidence(2), evidence(3)]):
        with pytest.raises(ValidationError):
            CanonicalExplainer(**base, bullets=["Point one"], sources=sources)
    with pytest.raises(ValidationError):
        CanonicalExplainer(**base, bullets=[f"Point {i}" for i in range(7)],
                           sources=[evidence(1), evidence(2)])
    assert BlockedExplainer(topic_key="exit-load", reason="missing_official_sources").kind == "blocked"


def test_question_frequency_threshold() -> None:
    ids = [new_id("qst") for _ in range(5)]
    g = QuestionFrequencyGroup(group_id=new_id("grp"), iso_week="2026-W49",
                               canonical_question="What is the exit load?", intent="factual",
                               question_ids=ids)
    assert g.meets_pulse_threshold and g.member_count == 5
    g4 = g.model_copy(update={"question_ids": ids[:4]})
    assert not g4.meets_pulse_threshold


# ------------------------------------------------------------------ approvals
def _content_action(**kw):
    return ApprovalAction(kind="content_approval", action_type="content_review",
                          target_type="weekly_pulse", target_id=new_id("run"),
                          content_revision=1, content_sha256=sha256_text("x"), **kw)


def test_approval_binding_fields_required() -> None:
    assert _content_action().destination_fingerprint is None
    with pytest.raises(ValidationError):  # content approval cannot carry a destination
        _content_action(destination_fingerprint=H, destination_label="pulse-doc")
    with pytest.raises(ValidationError):  # action authorization needs a destination
        ApprovalAction(kind="action_authorization", action_type="google_docs_append",
                       target_type="weekly_pulse", target_id=new_id("run"), content_revision=1,
                       content_sha256=H)
    with pytest.raises(ValidationError):  # no send-email action exists
        ApprovalAction(kind="action_authorization", action_type="gmail_send_email",
                       target_type="weekly_pulse", target_id=new_id("run"), content_revision=1,
                       content_sha256=H, destination_fingerprint=H, destination_label="x")


def test_approval_record_decision_rules() -> None:
    with pytest.raises(ValidationError):  # approved without approver
        ApprovalRecord(approval_id=new_id("apr"), action=_content_action(), status="approved",
                       created_at=NOW)
    action = ApprovalAction(kind="action_authorization", action_type="gmail_create_draft",
                            target_type="weekly_pulse", target_id=new_id("run"),
                            content_revision=1, content_sha256=H, destination_fingerprint=H,
                            destination_label="pm-team")
    with pytest.raises(ValidationError):  # authorization must reference a content approval
        ApprovalRecord(approval_id=new_id("apr"), action=action, created_at=NOW)
    rec = ApprovalRecord(approval_id=new_id("apr"), action=action, created_at=NOW,
                         content_approval_id=new_id("apr"))
    assert rec.status == "pending"


def test_execution_record_rules() -> None:
    with pytest.raises(ValidationError):
        ExecutionRecord(execution_id="exe_" + "a" * 30, approval_id=new_id("apr"),
                        action_type="content_review", mode="dry_run", status="reserved",
                        created_at=NOW)
    with pytest.raises(ValidationError):
        ExecutionRecord(execution_id="exe_" + "a" * 30, approval_id=new_id("apr"),
                        action_type="google_docs_append", mode="dry_run", status="succeeded",
                        created_at=NOW)


def test_union_adapter_never_echoes_input() -> None:
    with pytest.raises(ValidationError) as exc:
        REPLY_DRAFT_ADAPTER.validate_python(
            {**_reply_base(body=f"Your PAN {SYNTH_PAN} is linked."), "kind": "refusal",
             "refused_intent": "advice", "question_id": f"bad {SYNTH_PHONE}"}
        )
    assert SYNTH_PAN not in str(exc.value) and SYNTH_PHONE not in str(exc.value)
