"""Source registry, review windows, and approval binding primitives."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from groww_capstone.approvals.binding import (
    content_sha256,
    destination_fingerprint,
    execution_id,
    verify_binding,
)
from groww_capstone.errors import (
    ApprovalError,
    SourceRegistryError,
    SourceUrlNotApprovedError,
    WindowError,
)
from groww_capstone.feedback.windows import (
    assess_sufficiency,
    historical_window,
    is_stale,
    live_window,
)
from groww_capstone.knowledge.source_registry import (
    SourceRegistry,
    default_registry_path,
    load_registry,
)
from groww_capstone.models.common import new_id
from groww_capstone.models.domain import ApprovalAction, ApprovalRecord
from groww_capstone.models.enums import ActionType, DatasetKind

# Synthetic hosts on the reserved .test TLD: these are NOT real or approved sources.
REGISTRY = {
    "version": 1,
    "status": "configured",
    "approved_hosts": [
        {"hostname": "docs.example-amc.test", "path_prefixes": ["/schemes/"],
         "publisher": "Synthetic AMC"},
    ],
    "schemes": [
        {"scheme_id": "syn-fund-a", "display_name": "Synthetic Fund A", "aliases": ["fund a"]},
    ],
    "sources": [
        {"source_id": "syn-sid-1", "title": "Synthetic SID", "publisher": "Synthetic AMC",
         "official_url": "https://docs.example-amc.test/schemes/fund-a/sid.pdf",
         "category": "scheme_information_document", "scheme_name": "Synthetic Fund A",
         "scheme_id": "syn-fund-a", "plan_type": "direct",
         "corpus_origin": "reconstructed_replacement"},
        {"source_id": "syn-kim-1", "title": "Synthetic KIM", "publisher": "Synthetic AMC",
         "official_url": "https://docs.example-amc.test/schemes/fund-a/kim.pdf",
         "category": "key_information_memorandum", "scheme_name": "Synthetic Fund A",
         "scheme_id": "syn-fund-a", "plan_type": "direct",
         "corpus_origin": "reconstructed_replacement"},
    ],
}


@pytest.fixture
def registry() -> SourceRegistry:
    return SourceRegistry.model_validate(REGISTRY)


# ------------------------------------------------------------------ registry
def test_shipped_registry_is_honestly_labelled_reconstructed() -> None:
    """Phase 3: configured, but never presented as the assignment-provided corpus."""
    reg = load_registry(default_registry_path())
    assert reg.is_configured
    origins = {s.corpus_origin.value for s in reg.sources}
    assert "assignment_provided" not in origins
    assert origins <= {"reconstructed_replacement", "additional_educational"}
    assert "reconstructed" in reg.corpus_disclosure.lower()
    assert "assignment-sources-unverified" in {b.blocker_id for b in reg.blockers}


def test_listed_source_url_is_approved(registry: SourceRegistry) -> None:
    src = registry.require_approved_url("https://docs.example-amc.test/schemes/fund-a/sid.pdf")
    assert src.source_id == "syn-sid-1"


@pytest.mark.parametrize(
    "url",
    [
        "https://docs.example-amc.test/schemes/fund-b/other.pdf",  # approved host+path, not listed
        "http://docs.example-amc.test/schemes/fund-a/sid.pdf",  # not https
        "https://docs.example-amc.test.evil.test/schemes/fund-a/sid.pdf",  # suffix trick
        "https://evil-docs.example-amc.test/schemes/fund-a/sid.pdf",
        "https://example-amc.test/schemes/fund-a/sid.pdf",  # parent domain
        "https://docs.example-amc.test@evil.test/schemes/fund-a/sid.pdf",  # userinfo trick
        "https://DOCS.example-amc.test/schemes/fund-a/sid.pdf",  # case trick
        "https://docs.example-amc.test./schemes/fund-a/sid.pdf",  # trailing dot
        "https://docs.example-amc.test:8443/schemes/fund-a/sid.pdf",
        "https://docs.example-amc.test/schemes/../admin/sid.pdf",
        "https://docs.example-amc.test/schemes/%2e%2e/admin",
        "https://docs.example-amc.test/schemes%2ffund-a/sid.pdf",
        "https://docs.example-amc.test/other/fund-a/sid.pdf",  # path outside prefix
        "https://docs.example-amc.test/schemes/fund-a/sid.pdf#page=2",
        "https://xn--docs-amc-test.test/schemes/fund-a/sid.pdf",
        "https://192.0.2.10/schemes/fund-a/sid.pdf",
        "https://docs.example-amc.test\\@evil.test/schemes/",
        "javascript:alert(1)",
    ],
)
def test_deceptive_or_unlisted_urls_rejected(registry: SourceRegistry, url: str) -> None:
    assert not registry.is_approved_url(url)


def test_redirects_must_stay_on_host_and_end_approved(registry: SourceRegistry) -> None:
    original = "https://docs.example-amc.test/schemes/fund-a/sid.pdf"
    kim = "https://docs.example-amc.test/schemes/fund-a/kim.pdf"
    assert registry.validate_redirect_chain(original, [original]).source_id == "syn-sid-1"
    with pytest.raises(SourceUrlNotApprovedError):  # would mis-attribute another source's content
        registry.validate_redirect_chain(original, [kim])
    with pytest.raises(SourceUrlNotApprovedError):
        registry.validate_redirect_chain(original, ["https://cdn.evil.test/sid.pdf"])
    with pytest.raises(SourceUrlNotApprovedError):
        registry.validate_redirect_chain(
            original, ["https://docs.example-amc.test/schemes/fund-a/unlisted.pdf"]
        )


def test_registry_structural_rules() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):  # unconfigured with sources
        SourceRegistry.model_validate({**REGISTRY, "status": "unconfigured"})
    with pytest.raises(ValidationError):  # configured without sources
        SourceRegistry.model_validate({**REGISTRY, "sources": []})
    bad_source = dict(REGISTRY["sources"][0], official_url="https://blog.example.test/schemes/x")
    with pytest.raises(ValidationError):  # source on an unapproved host
        SourceRegistry.model_validate({**REGISTRY, "sources": [bad_source]})
    bad_host = {"hostname": "Docs.Example.test", "path_prefixes": ["/"], "publisher": "X Y"}
    with pytest.raises(ValidationError):
        SourceRegistry.model_validate({**REGISTRY, "approved_hosts": [bad_host]})


def test_load_registry_errors_are_safe(tmp_path: Path) -> None:
    bad = tmp_path / "registry.yaml"
    bad.write_text("version: 1\nstatus: maybe\n", encoding="utf-8")
    with pytest.raises(SourceRegistryError) as exc:
        load_registry(bad)
    assert "status" in str(exc.value)


# ------------------------------------------------------------------ windows
def test_historical_window_needs_explicit_period_and_is_labelled() -> None:
    w = historical_window(iso_week="2026-W38")
    assert (w.start, w.end) == (date(2026, 9, 14), date(2026, 9, 20))
    assert w.label.startswith("Historical dataset") and "not current" in w.label
    assert historical_window(as_of=date(2026, 9, 19)).iso_week == "2026-W38"
    with pytest.raises(WindowError):
        historical_window()
    with pytest.raises(WindowError):
        historical_window(iso_week="2026-W38", as_of=date(2026, 9, 19))
    with pytest.raises(WindowError):
        historical_window(iso_week="week 38")


def test_live_window_uses_ist_week_boundaries() -> None:
    # 2026-12-06 20:00 UTC is 2026-12-07 01:30 IST (a Monday): IST decides the week.
    now = datetime(2026, 12, 6, 20, 0, tzinfo=UTC)
    current = live_window(now=now, last_complete_week=False)
    assert current.iso_week == "2026-W50" and current.start == date(2026, 12, 7)
    previous = live_window(now=now)
    assert previous.iso_week == "2026-W49"
    assert previous.mode is DatasetKind.LIVE and previous.label.startswith("Live data")


def test_sufficiency_and_staleness() -> None:
    assert not assess_sufficiency(4, 10).sufficient
    assert assess_sufficiency(4, 10).reason == "insufficient_reviews"
    assert assess_sufficiency(10, 10).sufficient
    now = datetime(2026, 12, 6, tzinfo=UTC)
    assert is_stale(date(2026, 9, 19), max_age_days=14, now=now)
    assert not is_stale(date(2026, 12, 1), max_age_days=14, now=now)
    assert is_stale(None, max_age_days=14, now=now)


# ------------------------------------------------------------------ approval binding
def _authorization(content: str, fingerprint: str, revision: int = 2) -> ApprovalRecord:
    return ApprovalRecord(
        approval_id=new_id("apr"),
        action=ApprovalAction(kind="action_authorization", action_type="google_docs_append",
                              target_type="weekly_pulse", target_id="run_abcdefghij",
                              content_revision=revision, content_sha256=content_sha256(content),
                              destination_fingerprint=fingerprint, destination_label="pulse-doc"),
        status="approved", approver_id="pm-reviewer", decided_at=datetime.now(UTC),
        created_at=datetime.now(UTC), content_approval_id=new_id("apr"),
    )


def test_destination_fingerprints_are_exact_and_normalised() -> None:
    a = destination_fingerprint(ActionType.GMAIL_CREATE_DRAFT, recipients=["A@x.test", "b@x.test"])
    b = destination_fingerprint(ActionType.GMAIL_CREATE_DRAFT, recipients=["b@x.test", "a@x.test"])
    c = destination_fingerprint(ActionType.GMAIL_CREATE_DRAFT, recipients=["a@x.test"])
    assert a == b != c
    d1 = destination_fingerprint(ActionType.GOOGLE_DOCS_APPEND, document_id="doc-1")
    d2 = destination_fingerprint(ActionType.GOOGLE_DOCS_APPEND, document_id="doc-2")
    assert d1 != d2 and len(d1) == 64
    with pytest.raises(ApprovalError):
        destination_fingerprint(ActionType.CONTENT_REVIEW)


def test_verify_binding_detects_any_change() -> None:
    fp = destination_fingerprint(ActionType.GOOGLE_DOCS_APPEND, document_id="doc-1")
    record = _authorization("pulse body", fp)
    kwargs = dict(action_type=ActionType.GOOGLE_DOCS_APPEND, target_id="run_abcdefghij",
                  current_revision=2, payload_content="pulse body",
                  payload_destination_fingerprint=fp)
    verify_binding(record, **kwargs)
    for change in (
        {"payload_content": "pulse body edited"},
        {"current_revision": 3},
        {"payload_destination_fingerprint": destination_fingerprint(
            ActionType.GOOGLE_DOCS_APPEND, document_id="doc-2")},
        {"action_type": ActionType.GMAIL_CREATE_DRAFT},
        {"target_id": "run_otherotherx"},
    ):
        with pytest.raises(ApprovalError):
            verify_binding(record, **{**kwargs, **change})


def test_execution_id_is_deterministic_per_binding() -> None:
    fp = destination_fingerprint(ActionType.GOOGLE_DOCS_APPEND, document_id="doc-1")
    r1, r2 = _authorization("body", fp), _authorization("body", fp)
    assert execution_id(r1) == execution_id(r2)
    assert execution_id(r1) != execution_id(_authorization("body!", fp))
    assert execution_id(r1).startswith("exe_") and execution_id(r1)[4:].isalpha()
