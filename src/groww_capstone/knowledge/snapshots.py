"""Versioned, hash-verified source snapshots in the runtime directory (Phase 3).

A snapshot holds the *sanitized extraction* of one source revision — never raw HTML. Its
``content_sha256`` covers the source identity and the extracted blocks only (not fetch times), so
re-fetching unchanged content maps to the same revision. Snapshots live under
``<RUNTIME_DATA_DIR>/sources/snapshots/<source_id>/r0001-<hash12>.json`` and are **not committed**:
redistribution rights for full-text copies of these pages have not been established.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from groww_capstone.errors import AppError, ErrorCode
from groww_capstone.knowledge.extraction import EXTRACTOR_VERSION, Block, ExtractionResult
from groww_capstone.knowledge.facts import (
    NumericFact,
    classify_topics,
    extract_field_fact,
    extract_numeric_facts,
    stated_source_date,
)
from groww_capstone.knowledge.pdf_extraction import PDF_EXTRACTOR_VERSION
from groww_capstone.knowledge.source_registry import RegistrySource
from groww_capstone.privacy.detector import default_service

SNAPSHOT_FORMAT = 1
_SID_RE = re.compile(r"^[a-z0-9][a-z0-9_.\-]{0,63}$")


class SnapshotIntegrityError(AppError):
    code = ErrorCode.VALIDATION_FAILED
    public_message = "A source snapshot failed its integrity check."


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def content_hash(source_id: str, official_url: str, blocks: list[dict[str, Any]]) -> str:
    core = [{k: b[k] for k in ("kind", "level", "section_path", "text")} for b in blocks]
    return hashlib.sha256(_canonical({"source_id": source_id, "url": official_url,
                                      "blocks": core})).hexdigest()


@dataclass(frozen=True)
class Snapshot:
    data: dict[str, Any]

    @property
    def source_id(self) -> str:
        return str(self.data["source_id"])

    @property
    def revision(self) -> int:
        return int(self.data["revision"])

    @property
    def content_sha256(self) -> str:
        return str(self.data["content_sha256"])

    @property
    def blocks(self) -> list[dict[str, Any]]:
        return list(self.data["blocks"])

    @property
    def facts(self) -> list[dict[str, Any]]:
        return list(self.data["facts"])

    @property
    def canonical_text(self) -> str:
        return str(self.data["canonical_text"])


def build_snapshot_payload(
    source: RegistrySource, extraction: ExtractionResult, *, revision: int, fetched_at_iso: str,
    raw_sha256: str | None,
) -> dict[str, Any]:
    """Assemble the snapshot dict (canonical text, block offsets, topics, numeric facts)."""
    blocks: list[dict[str, Any]] = []
    facts: list[NumericFact] = []
    parts: list[str] = []
    cursor = 0
    for b in extraction.blocks:
        start, end = cursor, cursor + len(b.text)
        section = b.section_path[-1] if b.section_path else ""
        blocks.append({
            "kind": b.kind, "level": b.level, "section_path": list(b.section_path),
            "text": b.text, "start": start, "end": end,
            "topics": [t.value for t in classify_topics(b.text + " " + section)],
        })
        if b.kind == "field":
            field_fact = extract_field_fact(b.text, offset=start, section=section,
                                            scheme_id=source.scheme_id,
                                            plan_type=source.plan_type.value)
            if field_fact is not None:
                facts.append(field_fact)
            else:
                facts.extend(extract_numeric_facts(
                    b.text, offset=start, section=section, scheme_id=source.scheme_id,
                    plan_type=source.plan_type.value))
        elif b.kind != "heading":
            facts.extend(extract_numeric_facts(
                b.text, offset=start, section=section, scheme_id=source.scheme_id,
                plan_type=source.plan_type.value,
            ))
        parts.append(b.text)
        cursor = end + 1  # "\n" separator
    canonical_text = "\n".join(parts)
    stated = stated_source_date([b.text for b in extraction.blocks])
    payload = {
        "snapshot_format": SNAPSHOT_FORMAT,
        "source_id": source.source_id,
        "revision": revision,
        "official_url": source.official_url,
        "title": source.title,
        "publisher": source.publisher,
        "category": source.category.value,
        "corpus_origin": source.corpus_origin.value,
        "scheme_id": source.scheme_id,
        "scheme_name": source.scheme_name,
        "plan_type": source.plan_type.value,
        "extractor_version": (PDF_EXTRACTOR_VERSION if source.extraction.document_format == "pdf"
                              else EXTRACTOR_VERSION),
        "extraction_status": extraction.status.value,
        "flags": sorted(extraction.flags),
        "excluded_counts": dict(sorted(extraction.excluded_counts.items())),
        "redaction_counts": dict(sorted(extraction.redaction_counts.items())),
        "stated_effective_date": stated.isoformat() if stated else None,
        "plan_in_page_title": extraction.plan_in_title,
        "plan_in_structured_data": extraction.plan_in_structured_data,
        "first_fetched_at": fetched_at_iso,
        "raw_sha256": raw_sha256,
        "canonical_text": canonical_text,
        "blocks": blocks,
        "facts": [f.as_dict() for f in facts],
    }
    payload["content_sha256"] = content_hash(source.source_id, source.official_url, blocks)
    return payload


class SnapshotStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def relpath(self, source_id: str, revision: int, sha: str) -> str:
        if not _SID_RE.match(source_id):
            raise SnapshotIntegrityError(details={"reason_code": 1})
        return f"{source_id}/r{revision:04d}-{sha[:12]}.json"

    def write(self, payload: dict[str, Any]) -> str:
        # Defense in depth: nothing detectable as personal data may be stored.
        if default_service.scan_structure(
            [b["text"] for b in payload["blocks"]] + [payload["canonical_text"]]
        ).has_findings:
            raise SnapshotIntegrityError("Snapshot text failed the privacy check.")
        rel = self.relpath(payload["source_id"], payload["revision"], payload["content_sha256"])
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8"))
        os.replace(tmp, path)
        return rel

    def load(self, relpath: str, *, expected_sha256: str | None = None) -> Snapshot:
        path = (self.root / relpath).resolve()
        if self.root.resolve() not in path.parents:
            raise SnapshotIntegrityError(details={"reason_code": 2})
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise SnapshotIntegrityError("A source snapshot is missing or unreadable.") from None
        actual = content_hash(data["source_id"], data["official_url"], data["blocks"])
        if actual != data.get("content_sha256") or (expected_sha256 and actual != expected_sha256):
            raise SnapshotIntegrityError(details={"reason_code": 3})
        if "\n".join(b["text"] for b in data["blocks"]) != data["canonical_text"]:
            raise SnapshotIntegrityError(details={"reason_code": 4})
        return Snapshot(data)


def blocks_from_snapshot(snapshot: Snapshot) -> list[Block]:
    return [Block(b["kind"], b["text"], b["level"], tuple(b["section_path"]))
            for b in snapshot.blocks]
