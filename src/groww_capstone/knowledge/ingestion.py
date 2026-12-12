"""Official-source ingestion: registry → fetch → extract → snapshot → database (Phase 3).

Status rules (never optimistic):

* ``verified`` — the latest fetch succeeded and the extraction contained factual text
  (``complete`` or ``partial``); a hash-verified snapshot exists.
* ``stale`` — the latest attempt failed (fetch or extraction) but an earlier verified snapshot
  exists; it stays usable but is reported as stale. Also reported (at read time) when the last
  successful check is older than ``SOURCE_FRESHNESS_DAYS``.
* ``failed`` — no usable snapshot has ever been produced.

An empty, placeholder-only, or error-page extraction is never verified. Fetch dates are recorded as
``last_checked_at``; they are never used as a financial effective date.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime

from groww_capstone.knowledge.extraction import (
    EXTRACTOR_VERSION,
    decode_html,
    extract_html,
)
from groww_capstone.knowledge.fetcher import SourceFetcher
from groww_capstone.knowledge.pdf_extraction import PDF_EXTRACTOR_VERSION, extract_pdf
from groww_capstone.knowledge.snapshots import SnapshotStore, build_snapshot_payload
from groww_capstone.knowledge.source_registry import RegistrySource, SourceRegistry
from groww_capstone.logging import log_event
from groww_capstone.models.enums import ExtractionStatus, FetchStatus, VerificationStatus
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import isoformat_utc, utc_now

_log = logging.getLogger(__name__)
USABLE = (ExtractionStatus.COMPLETE, ExtractionStatus.PARTIAL)


@dataclass
class SourceIngestOutcome:
    source_id: str
    fetch_status: FetchStatus
    http_status: int | None
    extraction_status: ExtractionStatus | None
    verification_status: VerificationStatus
    revision: int | None
    new_revision: bool
    block_count: int = 0
    fact_count: int = 0
    flags: list[str] = field(default_factory=list)
    reason_code: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "source_id": self.source_id,
            "fetch_status": self.fetch_status.value,
            "http_status": self.http_status,
            "extraction_status": self.extraction_status.value if self.extraction_status else None,
            "verification_status": self.verification_status.value,
            "revision": self.revision,
            "new_revision": self.new_revision,
            "block_count": self.block_count,
            "fact_count": self.fact_count,
            "flags": self.flags,
            "reason_code": self.reason_code,
        }


def sync_registry(registry: SourceRegistry, storage: Storage) -> None:
    """Upsert static registry metadata (never verification state)."""
    for source in registry.sources:
        storage.sources.upsert(source)


def ingest_source(
    source: RegistrySource, *, fetcher: SourceFetcher, storage: Storage, store: SnapshotStore,
    now: datetime | None = None, pinned_sha256: str | None = None,
) -> SourceIngestOutcome:
    """Fetch, extract and store one source.

    Phase 11: with ``pinned_sha256`` (used by the deployment corpus migration) only an extraction
    whose content hash equals the pin is stored; changed content is recorded as a failed attempt
    (``content_changed_since_pin``) and never becomes a revision, so a deployment can only serve
    the exact content that was evaluated.
    """
    now = now or utc_now()
    previous = storage.sources.latest_revision(source.source_id)
    fallback = VerificationStatus.STALE if previous else VerificationStatus.FAILED

    result = fetcher.fetch(source)
    if not result.ok:
        storage.sources.record_fetch_attempt(
            source.source_id, attempted_at=now, fetch_status=result.status,
            http_status=result.http_status, reason_code=result.reason_code,
        )
        storage.sources.set_status(source.source_id, verification_status=fallback,
                                   fetch_status=result.status, attempted_at=now)
        return SourceIngestOutcome(source.source_id, result.status, result.http_status, None,
                                   fallback, previous.revision if previous else None, False,
                                   reason_code=result.reason_code)

    if source.extraction.document_format == "pdf":
        extraction = extract_pdf(result.body, source.extraction, plan_type=source.plan_type)
    else:
        extraction = extract_html(decode_html(result.body, result.content_type),
                                  source.extraction)
    flags = sorted(extraction.flags)
    if extraction.status not in USABLE:
        storage.sources.record_fetch_attempt(
            source.source_id, attempted_at=now, fetch_status=FetchStatus.FETCHED,
            http_status=result.http_status, extraction_status=extraction.status.value,
            reason_code="extraction_" + extraction.status.value,
        )
        storage.sources.set_status(source.source_id, verification_status=fallback,
                                   fetch_status=FetchStatus.FETCHED, attempted_at=now)
        return SourceIngestOutcome(source.source_id, FetchStatus.FETCHED, result.http_status,
                                   extraction.status, fallback,
                                   previous.revision if previous else None, False, flags=flags,
                                   reason_code="extraction_" + extraction.status.value)

    revision = storage.sources.max_revision(source.source_id) + 1
    payload = build_snapshot_payload(source, extraction, revision=revision,
                                     fetched_at_iso=isoformat_utc(now), raw_sha256=result.raw_sha256)
    if pinned_sha256 is not None and payload["content_sha256"] != pinned_sha256:
        storage.sources.record_fetch_attempt(
            source.source_id, attempted_at=now, fetch_status=FetchStatus.FETCHED,
            http_status=result.http_status, extraction_status=extraction.status.value,
            reason_code="content_changed_since_pin",
        )
        storage.sources.set_status(source.source_id, verification_status=fallback,
                                   fetch_status=FetchStatus.FETCHED, attempted_at=now)
        return SourceIngestOutcome(source.source_id, FetchStatus.FETCHED, result.http_status,
                                   extraction.status, fallback,
                                   previous.revision if previous else None, False, flags=flags,
                                   reason_code="content_changed_since_pin")
    existing =storage.sources.revision_by_hash(source.source_id, payload["content_sha256"])
    new_revision = existing is None
    if existing is not None:
        revision = existing.revision
        storage.sources.touch_revision(source.source_id, revision, now, result.raw_sha256)
    else:
        rel = store.write(payload)
        stated = payload["stated_effective_date"]
        storage.sources.add_revision(
            source.source_id, revision, payload["content_sha256"], now, rel,
            raw_sha256=result.raw_sha256, extraction_status=extraction.status.value,
            extractor_version=(PDF_EXTRACTOR_VERSION
                               if source.extraction.document_format == "pdf"
                               else EXTRACTOR_VERSION),
            effective_date=date.fromisoformat(stated) if stated else None,
            block_count=len(payload["blocks"]), fact_count=len(payload["facts"]), flags=flags,
        )
    storage.sources.record_fetch_attempt(
        source.source_id, attempted_at=now, fetch_status=FetchStatus.FETCHED,
        http_status=result.http_status, extraction_status=extraction.status.value,
        revision=revision,
    )
    storage.sources.set_status(source.source_id, verification_status=VerificationStatus.VERIFIED,
                               fetch_status=FetchStatus.FETCHED, attempted_at=now)
    log_event(_log, "source.ingested", source_id=source.source_id,
              status=extraction.status.value, count=len(payload["blocks"]))
    return SourceIngestOutcome(source.source_id, FetchStatus.FETCHED, result.http_status,
                               extraction.status, VerificationStatus.VERIFIED, revision,
                               new_revision, len(payload["blocks"]), len(payload["facts"]), flags)


def ingest_all(
    registry: SourceRegistry, *, fetcher: SourceFetcher, storage: Storage, store: SnapshotStore,
    source_ids: list[str] | None = None,
) -> list[SourceIngestOutcome]:
    """Ingest every (or the selected) registered source; one failure never stops the others."""
    sync_registry(registry, storage)
    selected = [s for s in registry.sources if source_ids is None or s.source_id in source_ids]
    return [ingest_source(s, fetcher=fetcher, storage=storage, store=store) for s in selected]
