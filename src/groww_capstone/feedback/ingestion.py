"""Privacy-safe review CSV ingestion (implemented, Phase 2).

Adapted from ``groww-review-agent`` (``collection/importers.py`` column handling and
``preprocessing/dedupe.py`` / ``normalize.py`` ideas) with these deliberate differences:

* No raw store and no unredacted quarantine: each row is read, sanitized by
  :func:`~groww_capstone.privacy.guards.guard_review_text`, and the raw values are dropped. Rejected
  rows are counted by reason code only.
* Only the allowlisted columns ``reviewId, content, score, at`` are read; all others are ignored.
* Review IDs derive from the source's external review ID (validated as a safe identifier), never
  from hashed raw text. The dedupe hash is computed over **sanitized, normalized** text.
* Reviews whose text was redacted are not quote-eligible.
* Everything is written in one transaction after the file is fully validated.
"""

from __future__ import annotations

import csv
import hashlib
import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

from groww_capstone.errors import IngestionFileError, PrivacyViolationError
from groww_capstone.logging import log_event
from groww_capstone.models.common import count_words, new_id, sha256_text, stable_id
from groww_capstone.models.domain import HISTORICAL_LABEL_PREFIX, ReviewImportResult, ReviewRecord
from groww_capstone.models.enums import DatasetKind, ImportRejectionReason
from groww_capstone.privacy.detector import default_service
from groww_capstone.privacy.guards import guard_review_text
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import IST, iso_week_label, ist_today

_log = logging.getLogger(__name__)

REQUIRED_COLUMNS: tuple[str, ...] = ("reviewId", "content", "score", "at")
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_ROWS = 100_000
MAX_CONTENT_CHARS = 5000
MIN_REVIEW_YEAR = 2008

_EXTERNAL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}$")
#: Canonical UUIDs (Play review IDs) are random identifiers, not personal data. Their all-digit
#: segments can resemble phone/account numbers, so they are accepted on structure; every other ID
#: format must also pass the privacy scan.
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
#: Identifier-length digit run (phone, Aadhaar, account, card) inside one UUID group.
_ID_LENGTH_DIGITS = re.compile(r"\d{9,}")


def external_id_is_safe(raw_id: str) -> bool:
    """Phase 3 hardening: UUID formatting alone never proves an ID is safe.

    Non-UUID IDs get the full detector. UUID-shaped IDs are checked group by group (hyphens are
    hard boundaries, so random hex does not form false cross-group numbers): any group holding an
    identifier-length digit run is rejected. Fails closed: a rare random UUID with 9+ consecutive
    digits in one group is rejected too (1 of the 73 historical IDs would be, measured 2026-12-06).
    """
    if _UUID_RE.match(raw_id):
        return not any(_ID_LENGTH_DIGITS.search(group) for group in raw_id.split("-"))
    return not default_service.contains_sensitive(raw_id)
_RATING_RE = re.compile(r"^\s*([1-5])(?:\.0+)?\s*$")
_SOURCE_LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_.\-]{0,63}$")
_CONTROL_RE = re.compile(r"[\u0000-\u0008\u000b-\u001f\u007f-\u009f​-‍⁠﻿]")


class _Reject(Exception):
    def __init__(self, reason: ImportRejectionReason) -> None:
        self.reason = reason


def normalize_review_text(text: str) -> str:
    """NFC, strip control/zero-width characters, collapse whitespace. Applied to sanitized text."""
    text = unicodedata.normalize("NFC", text)
    text = _CONTROL_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_review_date(value: str, *, today: date) -> date:
    """IST calendar date from ``YYYY-MM-DD`` or an ISO datetime.

    Aware datetimes are converted to IST. Naive datetimes are interpreted as UTC (the format the
    Play scraper exports); date-only values are taken as IST calendar dates.
    """
    value = (value or "").strip()
    if not value:
        raise _Reject(ImportRejectionReason.MISSING_FIELD)
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            day = date.fromisoformat(value)
        else:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            day = moment.astimezone(IST).date()
    except ValueError:
        raise _Reject(ImportRejectionReason.INVALID_DATE) from None
    if day.year < MIN_REVIEW_YEAR:
        raise _Reject(ImportRejectionReason.INVALID_DATE)
    if day > today + timedelta(days=1):
        raise _Reject(ImportRejectionReason.FUTURE_DATE)
    return day


@dataclass
class _Accepted:
    record: ReviewRecord
    redaction_counts: dict[str, int]


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


def _period_label(
    kind: DatasetKind, lo: date | None, hi: date | None, *, stale: bool, today: date
) -> str:
    if lo is None or hi is None:
        span = "no reviews imported"
    else:
        span = f"reviews dated {lo.isoformat()} to {hi.isoformat()} (IST)"
    if kind is DatasetKind.HISTORICAL:
        return f"{HISTORICAL_LABEL_PREFIX}: {span}; not current data"
    if stale and hi is not None:
        return f"Uploaded data (stale): {span}; newest review is {(today - hi).days} days old"
    return f"Live data: {span}"


def import_reviews_csv(
    path: Path,
    *,
    storage: Storage,
    dataset_kind: DatasetKind,
    source_label: str,
    live_max_age_days: int = 14,
    now: datetime | None = None,
) -> ReviewImportResult:
    """Import one review CSV. Returns an aggregate, privacy-safe summary."""
    if not _SOURCE_LABEL_RE.match(source_label):
        raise IngestionFileError("The source label must be a short lower-case token.")
    path = Path(path)
    if not path.is_file() or path.suffix.lower() != ".csv":
        raise IngestionFileError("The review file must be an existing .csv file.")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise IngestionFileError("The review file is too large.")

    today = ist_today(now)
    import_id = new_id("imp")
    file_sha256 = _file_sha256(path)
    rejections: Counter[ImportRejectionReason] = Counter()
    redaction_categories: Counter[str] = Counter()
    accepted: list[_Accepted] = []
    seen_ids: set[str] = set()
    seen_hashes: set[str] = set()
    rows_read = dup_id = dup_content = 0

    csv.field_size_limit(4 * 1024 * 1024)
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            header = reader.fieldnames or []
            missing = [c for c in REQUIRED_COLUMNS if c not in header]
            if missing:
                raise IngestionFileError(
                    "The review file is missing required columns: " + ", ".join(missing) + "."
                )
            for row in reader:
                rows_read += 1
                if rows_read > MAX_ROWS:
                    raise IngestionFileError("The review file has too many rows.")
                # Only allowlisted columns are touched; the raw row is discarded after this block.
                raw_id = (row.get("reviewId") or "").strip()
                raw_content = row.get("content")
                raw_score = row.get("score") or ""
                raw_at = row.get("at") or ""
                del row
                try:
                    item = _process_row(
                        raw_id, raw_content, raw_score, raw_at,
                        import_id=import_id, dataset_kind=dataset_kind, today=today,
                    )
                except _Reject as rej:
                    rejections[rej.reason] += 1
                    continue
                if item.record.external_review_id in seen_ids:
                    dup_id += 1
                    continue
                if item.record.text_sha256 in seen_hashes:
                    dup_content += 1
                    continue
                seen_ids.add(item.record.external_review_id)
                seen_hashes.add(item.record.text_sha256)
                accepted.append(item)
    except (UnicodeDecodeError, csv.Error):
        raise IngestionFileError("The review file is not a valid UTF-8 CSV.") from None

    # Deduplicate against what is already stored (re-imports are idempotent).
    stored_ids = storage.reviews.existing_external_ids(a.record.external_review_id for a in accepted)
    stored_hashes = storage.reviews.existing_text_hashes(a.record.text_sha256 for a in accepted)
    already_stored = 0
    final: list[_Accepted] = []
    for item in accepted:
        if item.record.external_review_id in stored_ids:
            already_stored += 1
        elif item.record.text_sha256 in stored_hashes:
            dup_content += 1
        else:
            final.append(item)

    records = [a.record for a in final]
    for a in final:
        redaction_categories.update(a.redaction_counts)
    dates = [r.review_date for r in records]
    lo, hi = (min(dates), max(dates)) if dates else (None, None)
    stale = hi is None or (today - hi).days > live_max_age_days
    result = ReviewImportResult(
        import_id=import_id,
        dataset_kind=dataset_kind,
        source_label=source_label,
        rows_read=rows_read,
        rows_imported=len(records),
        rows_duplicate_id=dup_id,
        rows_duplicate_content=dup_content,
        rows_already_stored=already_stored,
        rows_rejected=sum(rejections.values()),
        rows_redacted=sum(1 for r in records if r.was_redacted),
        rows_quote_eligible=sum(1 for r in records if r.quote_eligible),
        rejection_reasons=dict(rejections),
        redaction_categories=dict(sorted(redaction_categories.items())),
        min_review_date=lo,
        max_review_date=hi,
        reviews_per_iso_week=dict(sorted(Counter(r.iso_week for r in records).items())),
        rating_distribution=dict(sorted(Counter(r.rating for r in records).items())),
        data_is_stale=stale,
        period_label=_period_label(dataset_kind, lo, hi, stale=stale, today=today),
    )
    storage.reviews.save_import(result, file_sha256, records)
    log_event(
        _log,
        "ingestion.completed",
        import_id=import_id,
        dataset_kind=dataset_kind,
        rows_read=result.rows_read,
        rows_imported=result.rows_imported,
        rows_rejected=result.rows_rejected,
        rows_duplicate=result.rows_duplicate_id + result.rows_duplicate_content,
        rows_redacted=result.rows_redacted,
    )
    return result


def _process_row(
    raw_id: str,
    raw_content: str | None,
    raw_score: str,
    raw_at: str,
    *,
    import_id: str,
    dataset_kind: DatasetKind,
    today: date,
) -> _Accepted:
    if not raw_id or raw_content is None:
        raise _Reject(ImportRejectionReason.MISSING_FIELD)
    if not _EXTERNAL_ID_RE.match(raw_id):
        raise _Reject(ImportRejectionReason.INVALID_REVIEW_ID)
    if not external_id_is_safe(raw_id):
        raise _Reject(ImportRejectionReason.INVALID_REVIEW_ID)
    if not raw_content.strip():
        raise _Reject(ImportRejectionReason.EMPTY_CONTENT)
    if len(raw_content) > MAX_CONTENT_CHARS:
        raise _Reject(ImportRejectionReason.CONTENT_TOO_LONG)
    rating_match = _RATING_RE.match(raw_score)
    if not rating_match:
        raise _Reject(ImportRejectionReason.INVALID_RATING)
    review_date = parse_review_date(raw_at, today=today)

    try:
        sanitized = guard_review_text(raw_content)
    except PrivacyViolationError:
        raise _Reject(ImportRejectionReason.UNSAFE_CONTENT) from None
    text = normalize_review_text(sanitized.value)
    if not text or count_words(text) == 0:
        raise _Reject(ImportRejectionReason.EMPTY_CONTENT)
    if default_service.contains_sensitive(text):  # normalization must not expose anything
        raise _Reject(ImportRejectionReason.UNSAFE_CONTENT)

    counts = sanitized.report.as_safe_dict()
    try:
        record = ReviewRecord(
            review_id=stable_id("rev", raw_id),
            import_id=import_id,
            external_review_id=raw_id,
            dataset_kind=dataset_kind,
            text=text,
            text_sha256=sha256_text(text.casefold()),
            rating=int(rating_match.group(1)),
            review_date=review_date,
            iso_week=iso_week_label(review_date),
            was_redacted=sanitized.was_redacted,
            redaction_counts=counts,
            quote_eligible=not sanitized.was_redacted,
            word_count=count_words(text),
        )
    except ValidationError:
        raise _Reject(ImportRejectionReason.UNSAFE_CONTENT) from None
    return _Accepted(record, counts)
