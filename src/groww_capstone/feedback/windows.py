"""Review-period selection for historical and live modes (Asia/Kolkata weeks).

* Historical mode needs an explicit ISO week (or as-of date) and is always labelled
  "Historical dataset …" — it never claims to be current.
* Live mode uses the IST week containing "now" (or the last complete week) and flags data that is
  older than ``live_data_max_age_days`` as stale.
* :func:`assess_sufficiency` reports insufficient data instead of letting later phases invent
  content from too few reviews.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from groww_capstone.errors import WindowError
from groww_capstone.models.domain import HISTORICAL_LABEL_PREFIX
from groww_capstone.models.enums import DatasetKind, IncompleteReason
from groww_capstone.timeutils import ist_today, iso_week_label, parse_iso_week


@dataclass(frozen=True)
class ReviewWindow:
    mode: DatasetKind
    iso_week: str
    start: date  # Monday (IST)
    end: date  # Sunday (IST)
    as_of: date

    @property
    def label(self) -> str:
        span = f"ISO week {self.iso_week} ({self.start.isoformat()} to {self.end.isoformat()}, IST)"
        if self.mode is DatasetKind.HISTORICAL:
            return f"{HISTORICAL_LABEL_PREFIX}: {span}; not current data"
        return f"Live data: {span}"


def historical_window(*, iso_week: str | None = None, as_of: date | None = None) -> ReviewWindow:
    if (iso_week is None) == (as_of is None):
        raise WindowError("Historical mode needs exactly one of an ISO week or an as-of date.")
    if as_of is not None:
        iso_week = iso_week_label(as_of)
    try:
        start, end = parse_iso_week(iso_week or "")
    except ValueError:
        raise WindowError("Expected an ISO week like 2026-W38.") from None
    return ReviewWindow(DatasetKind.HISTORICAL, iso_week or "", start, end, as_of or end)


def live_window(*, now: datetime | None = None, last_complete_week: bool = True) -> ReviewWindow:
    today = ist_today(now)
    anchor = today - timedelta(days=7) if last_complete_week else today
    label = iso_week_label(anchor)
    start, end = parse_iso_week(label)
    return ReviewWindow(DatasetKind.LIVE, label, start, end, today)


@dataclass(frozen=True)
class Sufficiency:
    review_count: int
    minimum: int
    sufficient: bool
    reason: IncompleteReason | None


def assess_sufficiency(review_count: int, minimum: int) -> Sufficiency:
    if review_count < minimum:
        return Sufficiency(review_count, minimum, False, IncompleteReason.INSUFFICIENT_REVIEWS)
    return Sufficiency(review_count, minimum, True, None)


def is_stale(max_review_date: date | None, *, max_age_days: int, now: datetime | None = None) -> bool:
    if max_review_date is None:
        return True
    return (ist_today(now) - max_review_date).days > max_age_days
