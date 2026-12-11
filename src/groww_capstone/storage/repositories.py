"""Repository interfaces (Protocols) and their SQLite implementations.

The Protocols are the contract a future PostgreSQL implementation must satisfy. Every write that
accepts free text re-checks it with the privacy detector and refuses anything with a finding:
stored text must already have passed a sanitizing guard.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from groww_capstone.errors import PrivacyViolationError, StorageError
from groww_capstone.models.common import sha256_text
from groww_capstone.models.domain import (
    ApprovalAction,
    ApprovalRecord,
    ClarificationReplyDraft,
    EvidenceReference,
    ExecutionRecord,
    FactualReplyDraft,
    InsufficientEvidenceReply,
    RefusalReplyDraft,
    InvestorQuestion,
    ReplyDraft,
    ReviewImportResult,
    ReviewRecord,
    SourceRecord,
    WeeklyRun,
)
from groww_capstone.models.enums import (
    ApprovalStatus,
    DatasetKind,
    ExecutionStatus,
    FetchStatus,
    PlanType,
    QuestionStatus,
    VerificationStatus,
)
from groww_capstone.privacy.detector import PRIVACY_RULES_VERSION, default_service
from groww_capstone.storage.db import Database, translate_integrity_error
from groww_capstone.timeutils import isoformat_utc, parse_utc, utc_now


def current_revision_order(alias: str) -> str:
    """ORDER BY terms that pick a source's *current* revision (the one confirmed last).

    ``last_checked_at`` alone ties when two checks land in the same clock tick (Windows clock
    resolution is ~15.6 ms): a new revision and a revert to an older snapshot then carry identical
    timestamps. The tie is broken by the newest successful fetch attempt that confirmed each
    revision (``source_fetch_attempts.attempt_id`` is AUTOINCREMENT, so it records check order
    exactly), and only then by revision number (corpora copied without fetch attempts)."""
    return (
        f"{alias}.last_checked_at DESC,"
        " COALESCE((SELECT MAX(fa.attempt_id) FROM source_fetch_attempts fa"
        f"  WHERE fa.source_id = {alias}.source_id AND fa.revision = {alias}.revision"
        "  AND fa.fetch_status = 'fetched'), 0) DESC,"
        f" {alias}.revision DESC"
    )


def _ensure_sanitized(*texts: str | None) -> None:
    for text in texts:
        if text is None:
            continue
        report = default_service.detect(text)
        if report.has_findings:
            raise PrivacyViolationError(
                "Refusing to store text that contains sensitive identifiers.",
                details={"boundary": "storage", "categories": report.as_safe_dict()},
            )


def _ts(value: datetime | None) -> str | None:
    return isoformat_utc(value) if value is not None else None


def _run(db: Database, sql: str, params: Sequence[object] | dict[str, object]) -> None:
    try:
        with db.transaction() as conn:
            conn.execute(sql, params)
    except sqlite3.IntegrityError as exc:
        raise translate_integrity_error(exc) from None


# ================================================================== protocols
class SourceRepository(Protocol):
    def upsert(self, source: SourceRecord) -> None: ...
    def add_revision(
        self, source_id: str, revision: int, content_sha256: str, last_checked_at: datetime,
        snapshot_relpath: str | None = None,
    ) -> None: ...
    def get(self, source_id: str) -> SourceRecord | None: ...
    def list_all(self) -> list[SourceRecord]: ...


class ReviewRepository(Protocol):
    def save_import(self, result: ReviewImportResult, file_sha256: str,
                    reviews: Sequence[ReviewRecord]) -> None: ...
    def existing_external_ids(self, ids: Iterable[str]) -> set[str]: ...
    def existing_text_hashes(self, hashes: Iterable[str]) -> set[str]: ...
    def get(self, review_id: str) -> ReviewRecord | None: ...
    def count(self, dataset_kind: DatasetKind | None = None) -> int: ...
    def list_between(self, dataset_kind: DatasetKind, start: date, end: date) -> list[ReviewRecord]: ...
    def date_range(self, dataset_kind: DatasetKind) -> tuple[date, date] | None: ...


class QuestionRepository(Protocol):
    def add(self, question: InvestorQuestion) -> None: ...
    def get(self, question_id: str) -> InvestorQuestion | None: ...
    def list_by_week(self, iso_week: str) -> list[InvestorQuestion]: ...


class WeeklyRunRepository(Protocol):
    def add(self, run: WeeklyRun) -> None: ...
    def get(self, run_id: str) -> WeeklyRun | None: ...


class ReplyDraftRepository(Protocol):
    def create(self, draft: ReplyDraft) -> None: ...
    def add_revision(self, draft: ReplyDraft) -> None: ...
    def current_revision(self, draft_id: str) -> int | None: ...


class ApprovalRepository(Protocol):
    def add(self, record: ApprovalRecord) -> None: ...
    def decide(self, approval_id: str, status: ApprovalStatus, approver_id: str,
               decided_at: datetime) -> None: ...
    def get(self, approval_id: str) -> ApprovalRecord | None: ...


class ExecutionLedgerRepository(Protocol):
    def reserve(self, record: ExecutionRecord) -> None: ...
    def get(self, execution_id: str) -> ExecutionRecord | None: ...


# ================================================================== SQLite: sources
@dataclass(frozen=True)
class SourceRevisionRow:
    """Metadata of one stored snapshot revision (no content)."""

    source_id: str
    revision: int
    content_sha256: str
    raw_sha256: str | None
    last_checked_at: datetime
    snapshot_relpath: str | None
    extraction_status: str | None
    extractor_version: str | None
    effective_date: date | None
    block_count: int | None
    fact_count: int | None
    flags: tuple[str, ...]


@dataclass(frozen=True)
class FetchAttemptRow:
    source_id: str
    attempted_at: datetime
    fetch_status: FetchStatus
    http_status: int | None
    extraction_status: str | None
    revision: int | None
    reason_code: str | None


_SAFE_CODE = re.compile(r"^[a-z0-9_.,\-]{0,200}$")


class SqliteSourceRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def upsert(self, source: SourceRecord) -> None:
        """Insert or update registry metadata. Verification and fetch status are owned by
        :meth:`set_status` (ingestion) and are not overwritten for an existing row."""
        _ensure_sanitized(source.title, source.publisher, source.scheme_name)
        now = isoformat_utc(utc_now())
        _run(
            self._db,
            "INSERT INTO sources (source_id, title, publisher, official_url, category, scheme_name,"
            " verification_status, created_at, updated_at, corpus_origin, scheme_id, plan_type,"
            " fetch_status, linked_from_source_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(source_id) DO UPDATE SET title=excluded.title,"
            " publisher=excluded.publisher, official_url=excluded.official_url,"
            " category=excluded.category, scheme_name=excluded.scheme_name,"
            " corpus_origin=excluded.corpus_origin, scheme_id=excluded.scheme_id,"
            " plan_type=excluded.plan_type, linked_from_source_id=excluded.linked_from_source_id,"
            " updated_at=excluded.updated_at",
            (source.source_id, source.title, source.publisher, source.official_url,
             source.category.value, source.scheme_name, source.verification_status.value, now, now,
             source.corpus_origin.value if source.corpus_origin else None, source.scheme_id,
             source.plan_type.value, source.fetch_status.value,
             getattr(source, "linked_from", None)),
        )

    def set_status(
        self, source_id: str, *, verification_status: VerificationStatus,
        fetch_status: FetchStatus, attempted_at: datetime,
    ) -> None:
        _run(
            self._db,
            "UPDATE sources SET verification_status=?, fetch_status=?, last_fetch_attempt_at=?,"
            " updated_at=? WHERE source_id=?",
            (verification_status.value, fetch_status.value, isoformat_utc(attempted_at),
             isoformat_utc(utc_now()), source_id),
        )

    def add_revision(
        self, source_id: str, revision: int, content_sha256: str, last_checked_at: datetime,
        snapshot_relpath: str | None = None, *, raw_sha256: str | None = None,
        extraction_status: str | None = None, extractor_version: str | None = None,
        effective_date: date | None = None, block_count: int | None = None,
        fact_count: int | None = None, flags: Sequence[str] = (),
    ) -> None:
        flag_text = ",".join(sorted(flags))
        if not _SAFE_CODE.match(flag_text) or (
            extractor_version is not None and not _SAFE_CODE.match(extractor_version)
        ):
            raise StorageError("Revision flags must be safe codes.")
        _run(
            self._db,
            "INSERT INTO source_revisions (source_id, revision, content_sha256, last_checked_at,"
            " snapshot_relpath, created_at, raw_sha256, extraction_status, extractor_version,"
            " effective_date, block_count, fact_count, flags) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (source_id, revision, content_sha256, isoformat_utc(last_checked_at), snapshot_relpath,
             isoformat_utc(utc_now()), raw_sha256, extraction_status, extractor_version,
             effective_date.isoformat() if effective_date else None, block_count, fact_count,
             flag_text),
        )

    def touch_revision(self, source_id: str, revision: int, last_checked_at: datetime,
                       raw_sha256: str | None = None) -> None:
        """Record that an unchanged snapshot was re-checked."""
        _run(
            self._db,
            "UPDATE source_revisions SET last_checked_at=?, raw_sha256=COALESCE(?, raw_sha256)"
            " WHERE source_id=? AND revision=?",
            (isoformat_utc(last_checked_at), raw_sha256, source_id, revision),
        )

    def record_fetch_attempt(
        self, source_id: str, *, attempted_at: datetime, fetch_status: FetchStatus,
        http_status: int | None = None, extraction_status: str | None = None,
        revision: int | None = None, reason_code: str | None = None,
    ) -> None:
        if reason_code is not None and not _SAFE_CODE.match(reason_code):
            raise StorageError("Fetch reason must be a safe code.")
        _run(
            self._db,
            "INSERT INTO source_fetch_attempts (source_id, attempted_at, fetch_status, http_status,"
            " extraction_status, revision, reason_code) VALUES (?,?,?,?,?,?,?)",
            (source_id, isoformat_utc(attempted_at), fetch_status.value, http_status,
             extraction_status, revision, reason_code),
        )

    @staticmethod
    def _revision_row(row: sqlite3.Row) -> SourceRevisionRow:
        return SourceRevisionRow(
            source_id=row["source_id"], revision=row["revision"],
            content_sha256=row["content_sha256"], raw_sha256=row["raw_sha256"],
            last_checked_at=parse_utc(row["last_checked_at"]),
            snapshot_relpath=row["snapshot_relpath"], extraction_status=row["extraction_status"],
            extractor_version=row["extractor_version"],
            effective_date=date.fromisoformat(row["effective_date"]) if row["effective_date"] else None,
            block_count=row["block_count"], fact_count=row["fact_count"],
            flags=tuple(f for f in (row["flags"] or "").split(",") if f),
        )

    def latest_revision(self, source_id: str) -> SourceRevisionRow | None:
        """The *current* revision: the one confirmed by the most recent successful check.

        Content can revert to an earlier snapshot (same hash); that older revision is then current
        again, so ordering is by ``last_checked_at`` first, not by revision number. Same-tick
        ties are resolved deterministically by check order (see ``current_revision_order``)."""
        rows = self._db.query(
            "SELECT r.* FROM source_revisions r WHERE r.source_id = ?"
            f" ORDER BY {current_revision_order('r')} LIMIT 1",
            (source_id,),
        )
        return self._revision_row(rows[0]) if rows else None

    def max_revision(self, source_id: str) -> int:
        rows = self._db.query(
            "SELECT COALESCE(MAX(revision), 0) AS m FROM source_revisions WHERE source_id = ?",
            (source_id,),
        )
        return int(rows[0]["m"])

    def revision_by_hash(self, source_id: str, content_sha256: str) -> SourceRevisionRow | None:
        rows = self._db.query(
            "SELECT * FROM source_revisions WHERE source_id = ? AND content_sha256 = ?",
            (source_id, content_sha256),
        )
        return self._revision_row(rows[0]) if rows else None

    def fetch_attempts(self, source_id: str, limit: int = 20) -> list[FetchAttemptRow]:
        rows = self._db.query(
            "SELECT * FROM source_fetch_attempts WHERE source_id = ?"
            " ORDER BY attempt_id DESC LIMIT ?",
            (source_id, limit),
        )
        return [
            FetchAttemptRow(
                source_id=r["source_id"], attempted_at=parse_utc(r["attempted_at"]),
                fetch_status=FetchStatus(r["fetch_status"]), http_status=r["http_status"],
                extraction_status=r["extraction_status"], revision=r["revision"],
                reason_code=r["reason_code"],
            )
            for r in rows
        ]

    def _row_to_model(self, row: sqlite3.Row) -> SourceRecord:
        rev = self.latest_revision(row["source_id"])
        keys = row.keys()
        return SourceRecord(
            source_id=row["source_id"], title=row["title"], publisher=row["publisher"],
            official_url=row["official_url"], category=row["category"],
            scheme_name=row["scheme_name"], verification_status=row["verification_status"],
            revision=rev.revision if rev else 0,
            snapshot_sha256=rev.content_sha256 if rev else None,
            last_checked_at=rev.last_checked_at if rev else None,
            corpus_origin=row["corpus_origin"] if "corpus_origin" in keys else None,
            scheme_id=row["scheme_id"] if "scheme_id" in keys else None,
            plan_type=row["plan_type"] if "plan_type" in keys else PlanType.NOT_APPLICABLE,
            fetch_status=row["fetch_status"] if "fetch_status" in keys else FetchStatus.NOT_FETCHED,
            effective_date=rev.effective_date if rev else None,
        )

    def get(self, source_id: str) -> SourceRecord | None:
        rows = self._db.query("SELECT * FROM sources WHERE source_id = ?", (source_id,))
        return self._row_to_model(rows[0]) if rows else None

    def list_all(self) -> list[SourceRecord]:
        return [self._row_to_model(r) for r in self._db.query("SELECT * FROM sources ORDER BY source_id")]


class SqliteReviewRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def save_import(
        self, result: ReviewImportResult, file_sha256: str, reviews: Sequence[ReviewRecord]
    ) -> None:
        """Store the import summary and its sanitized reviews atomically."""
        _ensure_sanitized(result.period_label, *(r.text for r in reviews))
        now = isoformat_utc(utc_now())
        try:
            with self._db.transaction() as conn:
                conn.execute(
                    "INSERT INTO review_imports (import_id, dataset_kind, source_label, file_sha256,"
                    " privacy_rules_version, summary_json, created_at) VALUES (?,?,?,?,?,?,?)",
                    (result.import_id, result.dataset_kind.value, result.source_label, file_sha256,
                     PRIVACY_RULES_VERSION, result.model_dump_json(), now),
                )
                conn.executemany(
                    "INSERT INTO reviews (review_id, import_id, external_review_id, dataset_kind,"
                    " text_sanitized, text_sha256, rating, review_date, iso_week, was_redacted,"
                    " redaction_counts_json, quote_eligible, word_count, created_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        (r.review_id, r.import_id, r.external_review_id, r.dataset_kind.value,
                         r.text, r.text_sha256, r.rating, r.review_date.isoformat(), r.iso_week,
                         int(r.was_redacted), json.dumps(r.redaction_counts, sort_keys=True),
                         int(r.quote_eligible), r.word_count, now)
                        for r in reviews
                    ],
                )
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None

    def _existing(self, column: str, values: Iterable[str]) -> set[str]:
        if column not in ("external_review_id", "text_sha256"):
            raise StorageError()
        found: set[str] = set()
        batch = list(values)
        for i in range(0, len(batch), 500):
            chunk = batch[i : i + 500]
            marks = ",".join("?" * len(chunk))
            rows = self._db.query(
                f"SELECT {column} AS v FROM reviews WHERE {column} IN ({marks})",  # noqa: S608 - column allowlisted
                tuple(chunk),
            )
            found.update(r["v"] for r in rows)
        return found

    def existing_external_ids(self, ids: Iterable[str]) -> set[str]:
        return self._existing("external_review_id", ids)

    def existing_text_hashes(self, hashes: Iterable[str]) -> set[str]:
        return self._existing("text_sha256", hashes)

    @staticmethod
    def _to_model(row: sqlite3.Row) -> ReviewRecord:
        return ReviewRecord(
            review_id=row["review_id"], import_id=row["import_id"],
            external_review_id=row["external_review_id"], dataset_kind=row["dataset_kind"],
            text=row["text_sanitized"], text_sha256=row["text_sha256"], rating=row["rating"],
            review_date=date.fromisoformat(row["review_date"]), iso_week=row["iso_week"],
            was_redacted=bool(row["was_redacted"]),
            redaction_counts=json.loads(row["redaction_counts_json"]),
            quote_eligible=bool(row["quote_eligible"]), word_count=row["word_count"],
        )

    def get(self, review_id: str) -> ReviewRecord | None:
        rows = self._db.query("SELECT * FROM reviews WHERE review_id = ?", (review_id,))
        return self._to_model(rows[0]) if rows else None

    def count(self, dataset_kind: DatasetKind | None = None) -> int:
        if dataset_kind is None:
            return int(self._db.query("SELECT COUNT(*) AS n FROM reviews")[0]["n"])
        return int(
            self._db.query(
                "SELECT COUNT(*) AS n FROM reviews WHERE dataset_kind = ?", (dataset_kind.value,)
            )[0]["n"]
        )

    def list_between(self, dataset_kind: DatasetKind, start: date, end: date) -> list[ReviewRecord]:
        rows = self._db.query(
            "SELECT * FROM reviews WHERE dataset_kind = ? AND review_date BETWEEN ? AND ?"
            " ORDER BY review_date, review_id",
            (dataset_kind.value, start.isoformat(), end.isoformat()),
        )
        return [self._to_model(r) for r in rows]

    def date_range(self, dataset_kind: DatasetKind) -> tuple[date, date] | None:
        row = self._db.query(
            "SELECT MIN(review_date) AS lo, MAX(review_date) AS hi FROM reviews WHERE dataset_kind = ?",
            (dataset_kind.value,),
        )[0]
        if row["lo"] is None:
            return None
        return date.fromisoformat(row["lo"]), date.fromisoformat(row["hi"])


# ================================================================== SQLite: questions
class SqliteQuestionRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, question: InvestorQuestion, *, submission_key: str | None = None,
            conn: sqlite3.Connection | None = None) -> None:
        """Insert one sanitized question occurrence (status ``pending``). The text hash is of the
        *sanitized* text and is used only to detect accidental double submission."""
        _ensure_sanitized(question.text, question.scheme_name)
        if question.status is not QuestionStatus.PENDING:
            raise StorageError("New questions enter the queue as pending.")
        now = isoformat_utc(utc_now())
        occurrence = question.occurrence_id or (
            "occ_" + question.question_id.split("_", 1)[1])
        params = (
            question.question_id, occurrence, submission_key, question.text,
            sha256_text(question.text.casefold()), question.origin.value, question.status.value,
            question.intent.value if question.intent else None, question.scheme_name,
            int(question.was_redacted), json.dumps(question.redaction_counts, sort_keys=True),
            isoformat_utc(question.received_at), question.iso_week, question.frequency_group_id,
            now, now,
        )
        sql = ("INSERT INTO investor_questions (question_id, occurrence_id, submission_key,"
               " text_sanitized, text_sha256, origin, status, intent, scheme_name, was_redacted,"
               " redaction_counts_json, received_at, iso_week, frequency_group_id, created_at,"
               " updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
        if conn is not None:
            conn.execute(sql, params)
        else:
            _run(self._db, sql, params)

    @staticmethod
    def _to_model(row: sqlite3.Row) -> InvestorQuestion:
        return InvestorQuestion(
            question_id=row["question_id"], text=row["text_sanitized"], origin=row["origin"],
            status=row["status"], intent=row["intent"], scheme_name=row["scheme_name"],
            was_redacted=bool(row["was_redacted"]),
            redaction_counts=json.loads(row["redaction_counts_json"]),
            received_at=parse_utc(row["received_at"]), iso_week=row["iso_week"],
            frequency_group_id=row["frequency_group_id"],
            occurrence_id=row["occurrence_id"], terminal_outcome=row["terminal_outcome"],
            scheme_id=row["scheme_id"], plan_type=row["plan_type"], topic=row["topic"],
            factual_intent=row["factual_intent"],
            frequency_eligible=bool(row["frequency_eligible"]),
            attempt_count=row["attempt_count"], last_error_code=row["last_error_code"],
        )

    def get(self, question_id: str) -> InvestorQuestion | None:
        rows = self._db.query("SELECT * FROM investor_questions WHERE question_id = ?", (question_id,))
        return self._to_model(rows[0]) if rows else None

    def list_by_week(self, iso_week: str) -> list[InvestorQuestion]:
        rows = self._db.query(
            "SELECT * FROM investor_questions WHERE iso_week = ? ORDER BY received_at", (iso_week,)
        )
        return [self._to_model(r) for r in rows]


# ================================================================== SQLite: weekly runs
class SqliteWeeklyRunRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, run: WeeklyRun) -> None:
        _ensure_sanitized(run.period_label)
        now = isoformat_utc(utc_now())
        _run(
            self._db,
            "INSERT INTO weekly_runs (run_id, mode, iso_week, window_start, window_end, as_of_date,"
            " status, review_count, period_label, insufficient_reason, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (run.run_id, run.mode.value, run.iso_week, run.window_start.isoformat(),
             run.window_end.isoformat(), run.as_of_date.isoformat(), run.status.value,
             run.review_count, run.period_label,
             run.insufficient_reason.value if run.insufficient_reason else None,
             isoformat_utc(run.created_at), now),
        )

    def get(self, run_id: str) -> WeeklyRun | None:
        rows = self._db.query("SELECT * FROM weekly_runs WHERE run_id = ?", (run_id,))
        if not rows:
            return None
        r = rows[0]
        return WeeklyRun(
            run_id=r["run_id"], mode=r["mode"], iso_week=r["iso_week"],
            window_start=date.fromisoformat(r["window_start"]),
            window_end=date.fromisoformat(r["window_end"]),
            as_of_date=date.fromisoformat(r["as_of_date"]), status=r["status"],
            review_count=r["review_count"], period_label=r["period_label"],
            insufficient_reason=r["insufficient_reason"], created_at=parse_utc(r["created_at"]),
        )


# ================================================================== SQLite: reply drafts
@dataclass(frozen=True)
class ClaimRef:
    sentence_index: int
    chunk_id: str
    source_id: str
    source_revision: int
    start: int
    end: int


@dataclass(frozen=True)
class DraftRevisionMeta:
    """Safe metadata stored with a draft revision (codes, IDs, dates; never free text)."""

    topic: str | None = None
    scheme_id: str | None = None
    plan_type: str | None = None
    effective_date: date | None = None
    educational: EvidenceReference | None = None
    reason_code: str | None = None
    retrieval_attempts: int | None = None
    reviewer_revisions: int | None = None
    generation: str | None = None
    processing_run_id: str | None = None
    reviewer_verdict: str | None = None
    claims: tuple[ClaimRef, ...] = ()


def reply_content_sha256(draft: ReplyDraft) -> str:
    """Hash of everything an approver approves: kind, body, citation, footer date."""
    payload: dict[str, str] = {"kind": str(draft.kind), "body": draft.body}
    if isinstance(draft, RefusalReplyDraft) and draft.educational_link is not None:
        payload["educational_url"] = draft.educational_link.official_url
    if isinstance(draft, FactualReplyDraft):
        payload["citation_url"] = draft.citation.official_url
        payload["citation_revision"] = str(draft.citation.source_revision)
        payload["sources_last_updated"] = draft.sources_last_updated.isoformat()
    return sha256_text(json.dumps(payload, sort_keys=True))


class SqliteReplyDraftRepository:
    """Minimal draft persistence (Phase 2): enough to exercise revision-based invalidation."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def _insert_revision(self, conn: sqlite3.Connection, draft: ReplyDraft,
                         meta: DraftRevisionMeta | None = None) -> None:
        texts = [draft.body, draft.routing_note]
        if isinstance(draft, InsufficientEvidenceReply):
            texts += list(draft.documents_searched)
        if isinstance(draft, ClarificationReplyDraft):
            texts += list(draft.options)
        _ensure_sanitized(*texts)
        meta = meta or DraftRevisionMeta()
        citation = draft.citation if isinstance(draft, FactualReplyDraft) else None
        edu = draft.educational_link if isinstance(draft, RefusalReplyDraft) else meta.educational
        conn.execute(
            "INSERT INTO reply_draft_revisions (draft_id, revision, author, body,"
            " citation_source_id, citation_source_revision, sources_last_updated, routing_note,"
            " content_sha256, created_at, topic, scheme_id, plan_type, effective_date,"
            " educational_source_id, educational_source_revision, documents_attempted_json,"
            " clarification_options_json, reason_code, retrieval_attempts, reviewer_revisions,"
            " generation) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (draft.draft_id, draft.revision, draft.author.value, draft.body,
             citation.source_id if citation else None,
             citation.source_revision if citation else None,
             draft.sources_last_updated.isoformat() if isinstance(draft, FactualReplyDraft) else None,
             draft.routing_note, reply_content_sha256(draft), isoformat_utc(draft.created_at),
             meta.topic, meta.scheme_id, meta.plan_type,
             meta.effective_date.isoformat() if meta.effective_date else None,
             edu.source_id if edu else None, edu.source_revision if edu else None,
             json.dumps(list(draft.documents_searched)
                        if isinstance(draft, InsufficientEvidenceReply) else []),
             json.dumps(list(draft.options) if isinstance(draft, ClarificationReplyDraft) else []),
             meta.reason_code, meta.retrieval_attempts, meta.reviewer_revisions, meta.generation),
        )
        for pos, claim in enumerate(meta.claims, start=1):
            conn.execute(
                "INSERT INTO draft_claim_evidence (draft_id, revision, position, sentence_index,"
                " chunk_id, source_id, source_revision, start_offset, end_offset)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (draft.draft_id, draft.revision, pos, claim.sentence_index, claim.chunk_id,
                 claim.source_id, claim.source_revision, claim.start, claim.end),
            )

    def create(self, draft: ReplyDraft, meta: DraftRevisionMeta | None = None, *,
               conn: sqlite3.Connection | None = None) -> None:
        """Insert a draft and its first revision atomically (joins ``conn``'s transaction)."""
        if draft.revision != 1:
            raise StorageError("A new draft starts at revision 1.")
        now = isoformat_utc(utc_now())
        meta = meta or DraftRevisionMeta()

        def write(c: sqlite3.Connection) -> None:
            c.execute(
                "INSERT INTO reply_drafts (draft_id, question_id, kind, status, current_revision,"
                " processing_run_id, reviewer_verdict, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (draft.draft_id, draft.question_id, str(draft.kind), draft.status.value, 1,
                 meta.processing_run_id, meta.reviewer_verdict, now, now),
            )
            self._insert_revision(c, draft, meta)

        if conn is not None:
            write(conn)
            return
        try:
            with self._db.transaction() as c:
                write(c)
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None

    def add_revision(self, draft: ReplyDraft) -> None:
        """Store an edited revision; DB triggers invalidate approvals of older revisions."""
        current = self.current_revision(draft.draft_id)
        if current is None or draft.revision != current + 1:
            raise StorageError("Revisions must be added in sequence.")
        try:
            with self._db.transaction() as conn:
                self._insert_revision(conn, draft)
                conn.execute(
                    "UPDATE reply_drafts SET current_revision = ?, status = ?, updated_at = ?"
                    " WHERE draft_id = ?",
                    (draft.revision, draft.status.value, isoformat_utc(utc_now()), draft.draft_id),
                )
        except sqlite3.IntegrityError as exc:
            raise translate_integrity_error(exc) from None

    def current_revision(self, draft_id: str) -> int | None:
        rows = self._db.query("SELECT current_revision FROM reply_drafts WHERE draft_id = ?", (draft_id,))
        return int(rows[0]["current_revision"]) if rows else None

    def revision_hash(self, draft_id: str, revision: int) -> str | None:
        rows = self._db.query(
            "SELECT content_sha256 FROM reply_draft_revisions WHERE draft_id = ? AND revision = ?",
            (draft_id, revision),
        )
        return rows[0]["content_sha256"] if rows else None


# ================================================================== SQLite: approvals
class SqliteApprovalRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, record: ApprovalRecord) -> None:
        a = record.action
        _run(
            self._db,
            "INSERT INTO approval_records (approval_id, approval_kind, action_type, target_type,"
            " target_id, content_revision, content_sha256, destination_fingerprint,"
            " destination_label, content_approval_id, status, approver_id, decided_at,"
            " invalidated_at, invalidation_reason, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (record.approval_id, a.kind.value, a.action_type.value, a.target_type.value,
             a.target_id, a.content_revision, a.content_sha256, a.destination_fingerprint,
             a.destination_label, record.content_approval_id, record.status.value,
             record.approver_id, _ts(record.decided_at), _ts(record.invalidated_at),
             record.invalidation_reason, isoformat_utc(record.created_at)),
        )

    def decide(
        self, approval_id: str, status: ApprovalStatus, approver_id: str, decided_at: datetime
    ) -> None:
        if status not in (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED):
            raise StorageError("Only approve or reject decisions are recorded here.")
        with self._db.transaction() as conn:
            try:
                cur = conn.execute(
                    "UPDATE approval_records SET status = ?, approver_id = ?, decided_at = ?"
                    " WHERE approval_id = ? AND status = 'pending'",
                    (status.value, approver_id, isoformat_utc(decided_at), approval_id),
                )
            except sqlite3.IntegrityError as exc:
                raise translate_integrity_error(exc) from None
            if cur.rowcount != 1:
                raise StorageError("The approval is not pending.")

    def mark_consumed(self, approval_id: str) -> None:
        with self._db.transaction() as conn:
            cur = conn.execute(
                "UPDATE approval_records SET status = 'consumed' WHERE approval_id = ?"
                " AND status = 'approved'",
                (approval_id,),
            )
            if cur.rowcount != 1:
                raise StorageError("The approval is not approved.")

    def get(self, approval_id: str) -> ApprovalRecord | None:
        rows = self._db.query("SELECT * FROM approval_records WHERE approval_id = ?", (approval_id,))
        if not rows:
            return None
        r = rows[0]
        return ApprovalRecord(
            approval_id=r["approval_id"],
            action=ApprovalAction(
                kind=r["approval_kind"], action_type=r["action_type"], target_type=r["target_type"],
                target_id=r["target_id"], content_revision=r["content_revision"],
                content_sha256=r["content_sha256"],
                destination_fingerprint=r["destination_fingerprint"],
                destination_label=r["destination_label"],
            ),
            status=r["status"], content_approval_id=r["content_approval_id"],
            approver_id=r["approver_id"],
            decided_at=parse_utc(r["decided_at"]) if r["decided_at"] else None,
            created_at=parse_utc(r["created_at"]),
            invalidated_at=parse_utc(r["invalidated_at"]) if r["invalidated_at"] else None,
            invalidation_reason=r["invalidation_reason"],
        )


class SqliteExecutionLedgerRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def reserve(self, record: ExecutionRecord) -> None:
        """Insert a reservation. A duplicate execution ID or approval ID fails at the DB level."""
        if record.status is not ExecutionStatus.RESERVED:
            raise StorageError("New ledger rows must be reservations.")
        _run(
            self._db,
            "INSERT INTO execution_ledger (execution_id, approval_id, action_type, mode, status,"
            " external_ref, error_code, created_at, completed_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (record.execution_id, record.approval_id, record.action_type.value, record.mode.value,
             record.status.value, None, None, isoformat_utc(record.created_at), None),
        )

    def get(self, execution_id: str) -> ExecutionRecord | None:
        rows = self._db.query("SELECT * FROM execution_ledger WHERE execution_id = ?", (execution_id,))
        if not rows:
            return None
        r = rows[0]
        return ExecutionRecord(
            execution_id=r["execution_id"], approval_id=r["approval_id"],
            action_type=r["action_type"], mode=r["mode"], status=r["status"],
            external_ref=r["external_ref"], error_code=r["error_code"],
            created_at=parse_utc(r["created_at"]),
            completed_at=parse_utc(r["completed_at"]) if r["completed_at"] else None,
        )


# ================================================================== facade
class Storage:
    """All repositories over one database."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.sources = SqliteSourceRepository(db)
        self.reviews = SqliteReviewRepository(db)
        self.questions = SqliteQuestionRepository(db)
        self.weekly_runs = SqliteWeeklyRunRepository(db)
        self.reply_drafts = SqliteReplyDraftRepository(db)
        self.approvals = SqliteApprovalRepository(db)
        self.executions = SqliteExecutionLedgerRepository(db)
        from groww_capstone.storage.investor_queue import SqliteInvestorQueueRepository

        self.investor_queue = SqliteInvestorQueueRepository(db)  # Phase 4
        from groww_capstone.storage.weekly import SqliteWeeklyRepository

        self.weekly = SqliteWeeklyRepository(db)  # Phase 5
        from groww_capstone.storage.question_frequency import SqliteQuestionFrequencyRepository

        self.question_frequency = SqliteQuestionFrequencyRepository(db)  # Phase 6

    def close(self) -> None:
        self.db.close()
