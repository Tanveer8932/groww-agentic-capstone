"""Phase 5: review selection (IST weeks, live/historical, stale, dedupe) and theme clustering."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from fixtures import phase5
from fixtures.phase5 import UNIT_REVIEWS, rec
from fixtures.phase4 import llm_client

from groww_capstone.errors import WindowError
from groww_capstone.feedback import themes as T
from groww_capstone.feedback.selection import assess, load_reviews, select_period
from groww_capstone.feedback.ingestion import parse_review_date
from groww_capstone.llm.base import LlmProviderError
from groww_capstone.llm.client import OutputRejected
from groww_capstone.llm.fake import FakeProvider
from groww_capstone.models.common import sha256_text, stable_id
from groww_capstone.models.domain import ReviewRecord
from groww_capstone.models.enums import DatasetKind, IncompleteReason
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import iso_week_label

H, L = DatasetKind.HISTORICAL, DatasetKind.LIVE


# ------------------------------------------------------------------ selection
def test_ist_week_boundaries() -> None:
    # 2026-03-08 20:00 UTC is already Monday 2026-03-09 in IST (UTC+5:30): next ISO week
    d = parse_review_date("2026-03-08T20:00:00Z", today=date(2026, 12, 7))
    assert d == date(2026, 3, 9) and iso_week_label(d) == "2026-W11"
    d = parse_review_date("2026-03-08T18:00:00Z", today=date(2026, 12, 7))
    assert d == date(2026, 3, 8) and iso_week_label(d) == "2026-W10"


def test_historical_selection_needs_explicit_week(storage: Storage) -> None:
    with pytest.raises(WindowError):
        select_period(H, iso_week=None, storage=storage, live_max_age_days=14)
    p = select_period(H, iso_week="2026-w10", storage=storage, live_max_age_days=14)
    assert p.window.iso_week == "2026-W10"
    assert (p.window.start, p.window.end) == (date(2026, 3, 2), date(2026, 3, 8))
    assert p.label.startswith("Historical dataset") and "not current" in p.label


def test_live_selection_previous_complete_week_and_staleness(storage: Storage,
                                                             tmp_path: Path) -> None:
    now = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)  # Monday, IST
    p = select_period(L, iso_week=None, storage=storage, live_max_age_days=14, now=now)
    assert p.window.iso_week == "2026-W49" and p.stale and p.newest_review_date is None
    with pytest.raises(WindowError):  # the current week has not ended
        select_period(L, iso_week="2026-W50", storage=storage, live_max_age_days=14, now=now)
    phase5.import_rows(storage, tmp_path, [("2026-12-01", 1, "The app crashes on login daily."),
                                           ("2026-12-02", 2, "Payment failed but money blocked.")],
                       dataset=L, now=now)
    p = select_period(L, iso_week=None, storage=storage, live_max_age_days=14, now=now)
    assert not p.stale and p.label.startswith("Live data")
    later = datetime(2027, 1, 20, tzinfo=UTC)
    stale = select_period(L, iso_week=None, storage=storage, live_max_age_days=14, now=later)
    assert stale.stale and "stale" in stale.label
    sel = load_reviews(stale, storage)
    assert sel.input_count == 0
    assert assess(sel, 1).reason is IncompleteReason.STALE_DATA


def test_dedupe_short_and_dataset_revision(storage: Storage, tmp_path: Path) -> None:
    rows = [("2026-03-02", 1, "Support never replies to my chat!"),
            ("2026-03-03", 1, "support never replies to my chat"),  # near-duplicate
            ("2026-03-03", 5, "Nice app"),  # too short for analysis
            ("2026-03-04", 2, "Payment failed and the money is blocked.")]
    phase5.import_rows(storage, tmp_path, rows)
    p = select_period(H, iso_week="2026-W10", storage=storage, live_max_age_days=14)
    sel = load_reviews(p, storage)
    assert sel.input_count == 4 and sel.eligible_count == 2
    assert sorted(sel.exclusions.values()) == ["near_duplicate", "too_short"]
    again = load_reviews(p, storage)
    assert again.dataset_revision == sel.dataset_revision and len(sel.dataset_revision) == 64
    assert assess(sel, 3).reason is IncompleteReason.INSUFFICIENT_REVIEWS
    assert assess(sel, 2).sufficient


# ------------------------------------------------------------------ clustering
REVIEWS = UNIT_REVIEWS


def test_deterministic_clustering_counts_ranking_and_unclassified() -> None:
    res = T.cluster_reviews("run_abcdefghij", REVIEWS)
    assert len(res.themes) <= 5 and res.method == T.METHOD_DETERMINISTIC
    assert [t.review_count for t in res.themes] == [2, 2, 2]
    # tie on count → more 1-2★ reviews first → theme key
    assert [t.key for t in res.themes] == ["customer_support", "payments_withdrawals",
                                           "app_usability"]
    assert [t.low_rating_count for t in res.themes] == [2, 2, 1]
    assert [t.rank for t in res.themes] == [1, 2, 3]
    # single-member KYC and no-signal review are unclassified, never forced into a theme
    assert set(res.unclassified) == {REVIEWS[6].review_id, REVIEWS[7].review_id}
    members = [i for t in res.themes for i in t.review_ids]
    assert len(members) == len(set(members))  # one primary theme per review
    assert all(res.assignments[i].matched_terms for i in members)  # explainable
    again = T.cluster_reviews("run_abcdefghij", list(reversed(REVIEWS)))
    assert [(t.theme_id, t.review_ids) for t in again.themes] == \
        [(t.theme_id, t.review_ids) for t in res.themes]  # deterministic, order-independent


def test_maximum_five_themes_and_top_three() -> None:
    texts = ["support never replied to chat", "support ticket no response",
             "payment failed upi", "payment failed refund", "update hid navigation buttons",
             "update made screen slow", "charges and brokerage too high", "fees and charges deducted",
             "stop loss on chart please", "chart indicators wrong", "kyc documents again",
             "kyc verification form", "bonds and ipo feature", "sip stp request"]
    reviews = [rec(i, t + " in this app") for i, t in enumerate(texts)]
    res = T.cluster_reviews("run_abcdefghij", reviews)
    assert len(res.themes) == 5 and len(res.top) == 3
    assert len(res.unclassified) == len(reviews) - sum(t.review_count for t in res.themes)


def test_insufficient_theme_coverage_is_reported() -> None:
    res = T.cluster_reviews("run_abcdefghij", REVIEWS[:4])
    assert len(res.themes) == 2 and "insufficient_theme_coverage" in res.codes


def _llm_out(assignments, themes=None):  # type: ignore[no-untyped-def]
    return T.LlmClustering.model_validate({
        "themes": themes or [{"key": "a", "label": "Alpha", "description": "x desc"}],
        "assignments": assignments})


def test_llm_output_validation_rejects_unknown_and_duplicate_ids() -> None:
    ids = {REVIEWS[0].review_id, REVIEWS[1].review_id}
    T.validate_llm_clustering(_llm_out([{"review_id": REVIEWS[0].review_id, "theme_key": "a"}]),
                              ids)
    with pytest.raises(OutputRejected, match="unknown_review_id"):
        T.validate_llm_clustering(_llm_out([{"review_id": "rev_inventedidxx",
                                             "theme_key": "a"}]), ids)
    dup = [{"review_id": REVIEWS[0].review_id, "theme_key": "a"}] * 2
    with pytest.raises(OutputRejected, match="duplicate_primary_assignment"):
        T.validate_llm_clustering(_llm_out(dup), ids)
    with pytest.raises(OutputRejected, match="unknown_theme_key"):
        T.validate_llm_clustering(_llm_out([{"review_id": REVIEWS[0].review_id,
                                             "theme_key": "zzz"}]), ids)
    with pytest.raises(OutputRejected, match="digits_in_theme_label"):
        T.validate_llm_clustering(_llm_out([], [{"key": "a", "label": "Top 7 issues",
                                                 "description": "x desc"}]), ids)
    with pytest.raises(ValueError):
        T.rank_clusters("run_abcdefghij", {"rev_unknownxxxx": T.Assignment("rev_unknownxxxx", "a")},
                        REVIEWS, {"a": ("A", "d")}, T.METHOD_LLM)


def test_invalid_llm_output_and_provider_failure_fall_back() -> None:
    bad = json.dumps({"themes": [{"key": "a", "label": "A theme", "description": "desc"}],
                      "assignments": [{"review_id": "rev_inventedidxx", "theme_key": "a"}]})
    res = T.cluster_reviews("run_abcdefghij", REVIEWS, llm_client(FakeProvider([bad])))
    assert res.method == T.METHOD_DETERMINISTIC and res.fallback_reason == "llm_output_invalid"
    res = T.cluster_reviews("run_abcdefghij", REVIEWS,
                            llm_client(FakeProvider([LlmProviderError()])))
    assert res.fallback_reason == "llm_provider_unavailable"
    res = T.cluster_reviews("run_abcdefghij", REVIEWS, llm_client(FakeProvider([]), 0))
    assert res.fallback_reason == "llm_budget_exhausted"


def test_review_text_is_data_in_llm_requests() -> None:
    fake = FakeProvider([LlmProviderError()])
    T.cluster_reviews("run_abcdefghij", REVIEWS, llm_client(fake))
    req = fake.requests[0]
    assert "untrusted DATA" in req.system
    payload = json.loads(req.messages[0]["content"].split("\n", 1)[1])
    assert {p["review_id"] for p in payload} == {r.review_id for r in REVIEWS}
    assert not any("unit-" in json.dumps(p) for p in payload)  # external IDs never sent
