"""Bounded, section-scoped text extraction from official PDF documents (Phase 4).

Used only for supplemental scheme documents (KIM/SID/factsheet) that a registered scheme page links
to. Rules:

* The body must start with ``%PDF-``; encrypted PDFs, PDFs over ``pdf_max_pages`` pages, and PDFs
  without a usable text layer (scanned images) are rejected — nothing is OCR'd or guessed.
* Only the registry-declared sections are extracted (literal anchors). A section ends at a declared
  stop phrase, the next numbered heading ("12. …"), or ``max_lines`` lines.
* Text is kept verbatim apart from whitespace normalisation. A label line ending in ``:`` followed
  by bullet lines is emitted as one ``field`` block per bullet (``"<label> <bullet>"``) — the same
  label/value pairing the HTML extractor uses for page fields. Bullets that name a *different* plan
  than the registered source plan ("Regular Plan: …" in a Direct Plan source) are excluded and
  flagged, never relabelled.
* Every block records its page number in its section label ("Recurring Expenses (page 18)").
* Sensitive identifiers are redacted by the central detector; injection-like and performance text
  is excluded, exactly as for HTML.
"""

from __future__ import annotations

import io
import logging
import re

from groww_capstone.knowledge.extraction import (
    INJECTION_PATTERNS,
    PERFORMANCE_PATTERNS,
    Block,
    ExtractionResult,
    normalize_text,
)
from groww_capstone.knowledge.source_registry import ExtractionProfile, PdfSection
from groww_capstone.logging import log_event
from groww_capstone.models.enums import ExtractionStatus, PlanType
from groww_capstone.privacy.detector import default_service

_log = logging.getLogger(__name__)
PDF_EXTRACTOR_VERSION = "pdf-1"
MAX_PAGE_CHARS = 60_000
MIN_TEXT_CHARS = 500
_NUMBERED_HEADING = re.compile(r"^\d{1,2}\.\s+[A-Z][A-Za-z]")
_BULLET = re.compile(r"^[•●▪◦\-–]\s*")
_PLAN_BULLET = re.compile(r"(?i)^(direct|regular)\s+plan\s*:")


def _page_lines(text: str) -> list[str]:
    return [normalize_text(line) for line in text.splitlines() if normalize_text(line)]


def _units(lines: list[tuple[int, str]]) -> list[tuple[int, str, bool]]:
    """Join wrapped lines into logical units: (page, text, is_bullet)."""
    units: list[tuple[int, str, bool]] = []
    for page, line in lines:
        bullet = bool(_BULLET.match(line))
        text = _BULLET.sub("", line).strip()
        if not text:
            continue
        if units and not bullet and not units[-1][1].endswith((":", ".")):
            p, prev, was_bullet = units[-1]
            units[-1] = (p, f"{prev} {text}", was_bullet)
        else:
            units.append((page, text, bullet))
    return units


def _section_lines(pages: list[list[str]], section: PdfSection) -> list[tuple[int, str]] | None:
    anchor = section.anchor.casefold()
    for p_index, lines in enumerate(pages):
        for l_index, line in enumerate(lines):
            if anchor not in line.casefold():
                continue
            out: list[tuple[int, str]] = []
            flat = [(pi + 1, ln) for pi in range(p_index, len(pages))
                    for ln in (pages[pi][l_index:] if pi == p_index else pages[pi])]
            for page, ln in flat:
                if out and (_NUMBERED_HEADING.match(ln)
                            or any(s.casefold() in ln.casefold() for s in section.stop)):
                    break
                out.append((page, ln))
                if len(out) >= section.max_lines:
                    break
            return out
    return None


def extract_pdf(body: bytes, profile: ExtractionProfile, *, plan_type: PlanType
                ) -> ExtractionResult:
    if not body.startswith(b"%PDF-"):
        return ExtractionResult(ExtractionStatus.EMPTY, [], {"not_a_pdf"})
    try:
        from pypdf import PdfReader  # lazy: only supplemental-document ingestion needs it

        reader = PdfReader(io.BytesIO(body), strict=False)
        if reader.is_encrypted:
            return ExtractionResult(ExtractionStatus.EMPTY, [], {"pdf_encrypted"})
        page_count = len(reader.pages)
        if page_count > profile.pdf_max_pages:
            return ExtractionResult(ExtractionStatus.EMPTY, [], {"pdf_too_many_pages"})
        texts: list[str] = []
        flags: set[str] = set()
        for page in reader.pages:
            try:
                texts.append((page.extract_text() or "")[:MAX_PAGE_CHARS])
            except Exception:  # noqa: BLE001 - one unreadable page: record, never guess its text
                texts.append("")
                flags.add("pdf_page_unreadable")
    except Exception:  # noqa: BLE001 - malformed PDF: nothing trustworthy was extracted
        return ExtractionResult(ExtractionStatus.EMPTY, [], {"pdf_parse_error"})
    if sum(len(t.strip()) for t in texts) < MIN_TEXT_CHARS:
        return ExtractionResult(ExtractionStatus.EMPTY, [], flags | {"pdf_no_text_layer"})

    pages = [_page_lines(t) for t in texts]
    blocks: list[Block] = []
    redactions: dict[str, int] = {}
    excluded: dict[str, int] = {}

    def exclude(reason: str) -> None:
        excluded[reason] = excluded.get(reason, 0) + 1
        flags.add(reason)

    found = 0
    for section in profile.pdf_sections:
        lines = _section_lines(pages, section)
        if lines is None:
            flags.add("pdf_section_missing")
            continue
        found += 1
        units = _units(lines)
        label_text: str | None = None
        for page, text, is_bullet in units:
            path = (f"{section.label} (page {page})",)
            if text.endswith(":") and not is_bullet:
                label_text = text
                continue
            if is_bullet and label_text is not None:
                m = _PLAN_BULLET.match(text)
                if m and plan_type in (PlanType.DIRECT, PlanType.REGULAR) and (
                    m.group(1).lower() != plan_type.value
                ):
                    exclude("other_plan_statement")
                    continue
                kind, text = "field", f"{label_text} {text}"
            else:
                label_text = None
                kind = "paragraph"
            if INJECTION_PATTERNS.search(text):
                exclude("injection_like_text")
                continue
            if PERFORMANCE_PATTERNS.search(text):
                exclude("performance_content")
                continue
            result = default_service.redact(text)
            if result.report.has_findings:
                for cat, n in result.report.as_safe_dict().items():
                    redactions[cat] = redactions.get(cat, 0) + n
                text = result.text
            blocks.append(Block(kind, text, 0, path))

    if not found:
        status = ExtractionStatus.LAYOUT_CHANGED
        blocks = []
    elif not blocks:
        status = ExtractionStatus.EMPTY
    elif found < len(profile.pdf_sections) or excluded:
        status = ExtractionStatus.PARTIAL
    else:
        status = ExtractionStatus.COMPLETE
    flags.add("pdf_section_scoped")
    log_event(_log, "source.pdf_extracted", status=status.value, count=len(blocks))
    return ExtractionResult(status, blocks, flags, redactions, excluded, None, None, None)
