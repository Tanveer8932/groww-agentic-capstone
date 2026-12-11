"""Privacy-safe CSV ingestion (synthetic CSVs only)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fixtures.synthetic import SYNTH_AADHAAR, SYNTH_OTP, SYNTH_PAN, SYNTH_PHONE, spaced

from groww_capstone.errors import IngestionFileError
from groww_capstone.feedback.ingestion import import_reviews_csv
from groww_capstone.models.enums import DatasetKind, ImportRejectionReason
from groww_capstone.storage.repositories import Storage

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
R = ImportRejectionReason


def row(rid: str, content: str, score: str = "4", at: str = "2026-09-15") -> dict[str, str]:
    return {"reviewId": rid, "content": content, "score": score, "at": at}


def run(storage: Storage, path: Path, kind: DatasetKind = DatasetKind.HISTORICAL):
    return import_reviews_csv(path, storage=storage, dataset_kind=kind, source_label="synthetic",
                              now=NOW)


def test_valid_csv_imports_with_historical_labels(storage: Storage, write_csv) -> None:
    path = write_csv([
        row("syn-1", "The app crashes when I open my SIP page.", "1", "2026-09-14"),
        row("syn-2", "Withdrawal took five days to reach my bank.", "2", "2026-09-19"),
        row("syn-3", "Great interface, easy to start investing.", "5", "2026-07-24"),
    ])
    result = run(storage, path)
    assert (result.rows_read, result.rows_imported, result.rows_rejected) == (3, 3, 0)
    assert result.min_review_date == date(2026, 7, 24)
    assert result.max_review_date == date(2026, 9, 19)
    assert result.reviews_per_iso_week == {"2026-W30": 1, "2026-W38": 2}
    assert result.rating_distribution == {1: 1, 2: 1, 5: 1}
    assert result.period_label.startswith("Historical dataset") and result.data_is_stale
    stored = storage.reviews.list_between(DatasetKind.HISTORICAL, date(2026, 9, 14), date(2026, 9, 20))
    assert len(stored) == 2 and all(r.dataset_kind is DatasetKind.HISTORICAL for r in stored)
    assert all(r.quote_eligible for r in stored)
    assert storage.reviews.count(DatasetKind.LIVE) == 0


def test_missing_columns_reject_whole_file(storage: Storage, write_csv) -> None:
    path = write_csv([{"reviewId": "x", "content": "text"}], header=["reviewId", "content"])
    with pytest.raises(IngestionFileError) as exc:
        run(storage, path)
    assert "score" in str(exc.value) and "at" in str(exc.value)
    assert storage.reviews.count() == 0


def test_invalid_rows_are_counted_by_reason_only(storage: Storage, write_csv) -> None:
    path = write_csv([
        row("ok-1", "Fine app overall for mutual funds."),
        row("bad-rating", "Rating is out of range here.", score="7"),
        row("bad-rating-2", "Rating is not a number here.", score="five"),
        row("bad-date", "Date cannot be parsed here.", at="19/09/2026"),
        row("future", "This review is from the future.", at="2027-01-30"),
        row("ancient", "This review predates the store.", at="1999-01-01"),
        row("", "Missing identifier on this row."),
        row("bad id with spaces", "Identifier contains spaces."),
        row("empty", "   "),
        row("ambiguous", "My reference 1234567890123456789012 failed again."),
    ])
    result = run(storage, path)
    assert result.rows_imported == 1
    assert result.rejection_reasons == {
        R.INVALID_RATING: 2, R.INVALID_DATE: 2, R.FUTURE_DATE: 1, R.MISSING_FIELD: 1,
        R.INVALID_REVIEW_ID: 1, R.EMPTY_CONTENT: 1, R.UNSAFE_CONTENT: 1,
    }
    summary = result.model_dump_json()
    assert "1234567890123456789012" not in summary and "Rating is out" not in summary


def test_duplicates_by_id_and_sanitized_content(storage: Storage, write_csv) -> None:
    path = write_csv([
        row("d-1", "Charges were not explained clearly."),
        row("d-1", "Same id, different text entirely."),
        row("d-2", "charges were  NOT explained clearly."),  # same after normalisation/casefold
        row("d-3", f"Call me {SYNTH_PHONE} about charges."),
        row("d-4", f"Call me +91 {SYNTH_PHONE[:5]} {SYNTH_PHONE[5:]} about charges."),
    ])
    result = run(storage, path)
    assert result.rows_imported == 2  # d-1 and d-3 (d-4 sanitizes to the same text as d-3)
    assert result.rows_duplicate_id == 1 and result.rows_duplicate_content == 2
    again = run(storage, path)  # re-import is idempotent
    assert again.rows_imported == 0 and again.rows_already_stored == 2


def test_privacy_sensitive_reviews_are_redacted_and_not_quotable(storage: Storage, write_csv) -> None:
    path = write_csv([
        row("p-1", f"KYC stuck, my PAN {SYNTH_PAN} and aadhaar {spaced(SYNTH_AADHAAR)}."),
        row("p-2", f"OTP is {SYNTH_OTP} but login still fails."),
        row("p-3", "Clean review about slow order execution."),
    ])
    result = run(storage, path)
    assert result.rows_imported == 3 and result.rows_redacted == 2
    assert result.rows_quote_eligible == 1
    assert result.redaction_categories == {"AADHAAR": 1, "OTP": 1, "PAN": 1}
    reviews = storage.reviews.list_between(DatasetKind.HISTORICAL, date(2026, 1, 1), date(2026, 12, 31))
    texts = {r.external_review_id: r for r in reviews}
    assert texts["p-1"].text == "KYC stuck, my PAN [PAN] and aadhaar [AADHAAR]."
    assert not texts["p-1"].quote_eligible and not texts["p-2"].quote_eligible
    assert texts["p-3"].quote_eligible


def test_no_raw_data_persisted_anywhere(storage: Storage, write_csv, tmp_path: Path) -> None:
    path = write_csv([row("raw-1", f"PAN {SYNTH_PAN} otp {SYNTH_OTP} phone {SYNTH_PHONE}.")])
    before = {p for p in tmp_path.rglob("*") if p.is_file()}
    run(storage, path)
    after = {p for p in tmp_path.rglob("*") if p.is_file()}
    new_files = after - before
    assert all(p.suffix in {".db", ".db-wal", ".db-shm"} or p.name.endswith(("-wal", "-shm"))
               for p in new_files)  # no intermediate copies
    dump = "\n".join(storage.db._conn.iterdump())  # noqa: SLF001
    for secret in (SYNTH_PAN, SYNTH_OTP, SYNTH_PHONE):
        assert secret not in dump


def test_live_mode_flags_stale_data(storage: Storage, write_csv) -> None:
    path = write_csv([row("live-1", "Recent upload but old review.", at="2026-09-19")])
    result = run(storage, path, kind=DatasetKind.LIVE)
    assert result.data_is_stale and result.period_label.startswith("Uploaded data (stale)")
    path2 = write_csv([row("live-2", "Fresh review about SIP dates.", at="2026-12-04")], name="b.csv")
    fresh = run(storage, path2, kind=DatasetKind.LIVE)
    assert not fresh.data_is_stale and fresh.period_label.startswith("Live data")


def test_datetime_formats_and_ist_conversion(storage: Storage, write_csv) -> None:
    path = write_csv([
        row("t-1", "Naive timestamps are treated as UTC values.", at="2026-09-14 20:00:00"),
        row("t-2", "Aware timestamps convert to IST dates.", at="2026-09-14T23:30:00+00:00"),
    ])
    run(storage, path)
    got = {r.external_review_id: r.review_date for r in
           storage.reviews.list_between(DatasetKind.HISTORICAL, date(2026, 9, 1), date(2026, 9, 30))}
    assert got == {"t-1": date(2026, 9, 15), "t-2": date(2026, 9, 15)}  # both after IST midnight


def test_non_csv_and_bad_encoding_rejected(storage: Storage, tmp_path: Path) -> None:
    txt = tmp_path / "reviews.txt"
    txt.write_text("x", encoding="utf-8")
    with pytest.raises(IngestionFileError):
        run(storage, txt)
    bad = tmp_path / "bad.csv"
    bad.write_bytes(b"reviewId,content,score,at\nid,\xff\xfe broken,1,2026-09-01\n")
    with pytest.raises(IngestionFileError):
        run(storage, bad)
    assert storage.reviews.count() == 0


def test_uuid_ids_accepted_but_identifier_shaped_ids_rejected(storage: Storage, write_csv) -> None:
    # Phase 3 hardening: UUID formatting alone no longer exempts an ID. An ordinary hex UUID is
    # accepted; a UUID whose group hides an identifier-length digit run (Aadhaar-length here) is
    # rejected, as are plain identifiers used as IDs.
    path = write_csv([
        row("8f1c2a3b-1234-4567-8912-3a5b7c9d0e1f", "Ordinary UUID is fine."),
        row("8f1c2a3b-1234-4567-8912-345678901234", "UUID hiding a 12-digit number is rejected."),
        row(SYNTH_PHONE, "A phone number used as an ID is rejected."),
        row(f"user-{SYNTH_PAN}", "A PAN inside an ID is rejected."),
    ])
    result = run(storage, path)
    assert result.rows_imported == 1
    assert result.rejection_reasons == {R.INVALID_REVIEW_ID: 3}
