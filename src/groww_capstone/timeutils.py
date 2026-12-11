"""Time helpers: store UTC, report and compute weeks in Asia/Kolkata."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def utc_now() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    """Aware datetime in UTC. Naive values are rejected (ambiguous)."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("naive datetime is not allowed; supply a timezone")
    return value.astimezone(UTC)


def to_ist(value: datetime) -> datetime:
    return ensure_utc(value).astimezone(IST)


def ist_today(now: datetime | None = None) -> date:
    return to_ist(now or utc_now()).date()


def iso_week_label(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def parse_iso_week(label: str) -> tuple[date, date]:
    """``'2026-W38'`` -> (Monday, Sunday) calendar dates of that ISO week."""
    try:
        year_part, week_part = label.strip().upper().split("-W")
        year, week = int(year_part), int(week_part)
        monday = date.fromisocalendar(year, week, 1)
    except (ValueError, AttributeError) as exc:
        raise ValueError("expected an ISO week like 2026-W38") from exc
    return monday, monday + timedelta(days=6)


def ist_day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    """[start, end) of an IST calendar day, expressed in UTC."""
    start = datetime.combine(day, time.min, tzinfo=IST)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def isoformat_utc(value: datetime) -> str:
    return ensure_utc(value).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_utc(text: str) -> datetime:
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return ensure_utc(value)
