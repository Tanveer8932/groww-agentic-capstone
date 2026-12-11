"""Weekly review selection: period, privacy-safe loading, deduplication, eligibility (Phase 5).

Builds on :mod:`groww_capstone.feedback.windows` (Asia/Kolkata ISO weeks, historical/live labels).

* **Historical mode** needs an explicit ISO week and is always labelled "Historical dataset …".
* **Live mode** uses an explicit ISO week or the previous complete IST week, reads **only**
  ``dataset_kind = 'live'`` rows (it never falls back to historical data), and is flagged stale
  when the newest live review is older than ``live_data_max_age_days``.
* **Deduplication** (adapted from ``groww-review-agent/preprocessing/dedupe.py``): exact text
  duplicates are impossible (``reviews.text_sha256`` is UNIQUE); near-duplicates are detected on
  a letters-and-digits-only casefolded key of the already-sanitized text, keeping the earliest
  review. Only opaque internal review IDs are used — external IDs are never read here.
* **Eligibility**: too-short reviews are excluded from analysis; every exclusion has a reason code.
* **Dataset revision**: SHA-256 over the sorted ``(review_id, text_sha256)`` pairs of the window,
  so the same data and week always produce the same run identity.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime

from groww_capstone.errors import WindowError
from groww_capstone.feedback.windows import ReviewWindow, historical_window, is_stale
from groww_capstone.models.domain import ReviewRecord
from groww_capstone.models.enums import DatasetKind, IncompleteReason
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import ist_today, iso_week_label, parse_iso_week

MIN_ANALYSIS_WORDS = 3
_DEDUPE_KEY = re.compile(r"[^0-9a-z]+")


class ExclusionReason:
    TOO_SHORT = "too_short"
    NEAR_DUPLICATE = "near_duplicate"


@dataclass(frozen=True)
class SelectedPeriod:
    window: ReviewWindow
    label: str
    stale: bool
    newest_review_date: date | None


@dataclass
class ReviewSelection:
    period: SelectedPeriod
    reviews: list[ReviewRecord]  # every review in the window (sanitized text only)
    eligible: list[ReviewRecord]
    exclusions: dict[str, str] = field(default_factory=dict)  # review_id -> reason code
    dataset_revision: str = ""

    @property
    def input_count(self) -> int:
        return len(self.reviews)

    @property
    def eligible_count(self) -> int:
        return len(self.eligible)


def select_period(mode: DatasetKind, *, iso_week: str | None, storage: Storage,
                  live_max_age_days: int, now: datetime | None = None) -> SelectedPeriod:
    """Resolve the reporting period. ``iso_week=None`` means the previous complete IST week."""
    today = ist_today(now)
    if iso_week is None:
        if mode is DatasetKind.HISTORICAL:
            raise WindowError("Historical mode needs an explicit ISO week (for example 2026-W35).")
        anchor = date.fromordinal(today.toordinal() - 7)
        iso_week = iso_week_label(anchor)
    try:
        start, end = parse_iso_week(iso_week)
    except ValueError:
        raise WindowError("Expected an ISO week like 2026-W38.") from None
    iso_week = iso_week_label(start)  # canonical spelling
    if mode is DatasetKind.HISTORICAL:
        window = historical_window(iso_week=iso_week)
        rng = storage.reviews.date_range(DatasetKind.HISTORICAL)
        return SelectedPeriod(window, window.label, stale=False,
                              newest_review_date=rng[1] if rng else None)
    if end >= today:
        raise WindowError("Live mode analyses complete IST weeks only; this week has not ended.")
    window = ReviewWindow(DatasetKind.LIVE, iso_week, start, end, today)
    rng = storage.reviews.date_range(DatasetKind.LIVE)
    newest = rng[1] if rng else None
    stale = is_stale(newest, max_age_days=live_max_age_days, now=now)
    label = window.label
    if stale:
        label += "; uploaded live data is stale" if newest else "; no live data uploaded"
    return SelectedPeriod(window, label, stale=stale, newest_review_date=newest)


def dedupe_key(text: str) -> str:
    return _DEDUPE_KEY.sub("", text.casefold())


def dataset_revision(mode: DatasetKind, reviews: list[ReviewRecord]) -> str:
    digest = hashlib.sha256(mode.value.encode("utf-8"))
    for r in sorted(reviews, key=lambda r: r.review_id):
        digest.update(f"|{r.review_id}:{r.text_sha256}".encode())
    return digest.hexdigest()


def load_reviews(period: SelectedPeriod, storage: Storage) -> ReviewSelection:
    w = period.window
    reviews = storage.reviews.list_between(w.mode, w.start, w.end)  # dataset_kind is exact
    exclusions: dict[str, str] = {}
    seen: dict[str, str] = {}
    eligible: list[ReviewRecord] = []
    for r in sorted(reviews, key=lambda r: (r.review_date, r.review_id)):
        key = dedupe_key(r.text)
        if r.word_count < MIN_ANALYSIS_WORDS:
            exclusions[r.review_id] = ExclusionReason.TOO_SHORT
            continue
        if key in seen:
            exclusions[r.review_id] = ExclusionReason.NEAR_DUPLICATE
            continue
        seen[key] = r.review_id
        eligible.append(r)
    return ReviewSelection(period, reviews, eligible, exclusions,
                           dataset_revision(w.mode, reviews))


@dataclass(frozen=True)
class SufficiencyResult:
    sufficient: bool
    reason: IncompleteReason | None


def assess(selection: ReviewSelection, minimum: int) -> SufficiencyResult:
    """Live data that is stale or absent never silently becomes a pulse."""
    if selection.period.window.mode is DatasetKind.LIVE:
        if selection.period.newest_review_date is None:
            return SufficiencyResult(False, IncompleteReason.NO_DATA)
        if selection.period.stale and selection.eligible_count < minimum:
            return SufficiencyResult(False, IncompleteReason.STALE_DATA)
    if selection.input_count == 0:
        return SufficiencyResult(False, IncompleteReason.NO_DATA)
    if selection.eligible_count < minimum:
        return SufficiencyResult(False, IncompleteReason.INSUFFICIENT_REVIEWS)
    return SufficiencyResult(True, None)
