"""Deterministic, provenance-preserving chunking of source snapshots (Phase 3).

Pattern adapted from ``Nutrition Assistant/backend/app/rag/chunking.py`` (section-aware chunks with
stable IDs and content hashes); no nutrition content, rules, or aliases were carried over.

Rules:

* A chunk never spans two sections, two sources, two schemes, or two plans (one source has at most
  one scheme and plan, and chunks are built per source).
* Blocks are atomic: a sentence, list item, or table row (with its column label) is never split,
  so numbers stay with their units, conditions, and exceptions. A block longer than the hard limit
  is split only at sentence boundaries.
* The chunk ID is derived from (source, revision, section path, ordinal, text); identical text in
  the same source revision is emitted once.
* ``start``/``end`` are offsets into the snapshot's canonical text, so every retrieved chunk can be
  traced to the exact snapshot bytes it came from.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass

from groww_capstone.knowledge.facts import classify_topics, split_sentences
from groww_capstone.knowledge.snapshots import Snapshot
from groww_capstone.models.common import digest_id

TARGET_WORDS = 110
MAX_WORDS = 180
CHUNKER_VERSION = "chunk-2"


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    source_id: str
    source_revision: int
    source_url: str
    source_title: str
    publisher: str
    category: str
    corpus_origin: str
    scheme_id: str | None
    scheme_name: str | None
    plan_type: str
    section: str
    section_path: tuple[str, ...]
    topics: tuple[str, ...]
    text: str
    embed_text: str
    content_sha256: str
    snapshot_sha256: str
    effective_dates: tuple[str, ...]  # stated in the chunk's own sentences; may be empty
    stated_source_date: str | None
    start: int
    end: int
    has_numeric: bool
    numeric_illustrative_only: bool
    #: Where the plan label for this chunk comes from: "content" (stated in the chunk text),
    #: "structured_data" / "page_title" (stated by the page itself), or None (only the registry
    #: URL implies it — not sufficient for plan-specific facts).
    plan_label_source: str | None

    def as_dict(self) -> dict[str, object]:
        d = asdict(self)
        d["section_path"] = list(self.section_path)
        d["topics"] = list(self.topics)
        d["effective_dates"] = list(self.effective_dates)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, object]) -> Chunk:
        data = dict(d)
        for key in ("section_path", "topics", "effective_dates"):
            data[key] = tuple(data[key])  # type: ignore[arg-type]
        return cls(**data)  # type: ignore[arg-type]


def _words(text: str) -> int:
    return len(text.split())


def _pieces(block: dict[str, object]) -> list[tuple[str, int, int]]:
    """A block as (text, start, end); oversized blocks are split at sentence boundaries."""
    text, start = str(block["text"]), int(block["start"])  # type: ignore[arg-type]
    if _words(text) <= MAX_WORDS:
        return [(text, start, start + len(text))]
    out: list[tuple[str, int, int]] = []
    cur_s = cur_e = None
    for s, e in split_sentences(text):
        if cur_s is not None and _words(text[cur_s:e]) > MAX_WORDS:
            out.append((text[cur_s:cur_e].strip(), start + cur_s, start + cur_e))  # type: ignore[index]
            cur_s = None
        if cur_s is None:
            cur_s = s
        cur_e = e
    if cur_s is not None:
        out.append((text[cur_s:cur_e].strip(), start + cur_s, start + cur_e))  # type: ignore[index]
    return out


def chunk_snapshot(snapshot: Snapshot) -> list[Chunk]:
    d = snapshot.data
    facts = snapshot.facts
    groups: list[tuple[tuple[str, ...], list[tuple[str, int, int]]]] = []
    for block in snapshot.blocks:
        if block["kind"] == "heading":
            continue
        path = tuple(block["section_path"])
        pieces = _pieces(block)
        if groups and groups[-1][0] == path:
            groups[-1][1].extend(pieces)
        else:
            groups.append((path, list(pieces)))

    chunks: list[Chunk] = []
    seen: set[str] = set()
    for path, pieces in groups:
        batch: list[tuple[str, int, int]] = []

        def emit(batch: list[tuple[str, int, int]], path: tuple[str, ...] = path) -> None:
            if not batch:
                return
            text = "\n".join(p[0] for p in batch)
            text_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if text_sha in seen:
                return
            seen.add(text_sha)
            start, end = batch[0][1], batch[-1][2]
            section = path[-1] if path else str(d["title"])
            in_chunk = [f for f in facts if f["start"] >= start and f["end"] <= end]
            ordinal = len(chunks)
            ident = hashlib.sha256("\x1f".join(
                [d["source_id"], str(d["revision"]), "/".join(path), str(ordinal), text_sha]
            ).encode("utf-8")).hexdigest()
            heading = " > ".join(path) if path else str(d["title"])
            plan = d["plan_type"]
            plan_source = None
            if plan in ("direct", "regular"):
                if re.search(rf"(?i)\b{plan}\s+plan\b", text):
                    plan_source = "content"
                elif d.get("plan_in_structured_data") == plan:
                    plan_source = "structured_data"
                elif d.get("plan_in_page_title") == plan:
                    plan_source = "page_title"
            chunks.append(Chunk(
                chunk_id=digest_id("chk", ident),
                source_id=d["source_id"], source_revision=int(d["revision"]),
                source_url=d["official_url"], source_title=d["title"], publisher=d["publisher"],
                category=d["category"], corpus_origin=d["corpus_origin"],
                scheme_id=d["scheme_id"], scheme_name=d["scheme_name"], plan_type=d["plan_type"],
                section=section, section_path=path,
                topics=tuple(t.value for t in classify_topics(heading + "\n" + text)),
                text=text,
                embed_text=f"{d['title']}\n{heading}\n{text}",
                content_sha256=text_sha, snapshot_sha256=snapshot.content_sha256,
                effective_dates=tuple(sorted({f["effective_date"] for f in in_chunk
                                              if f["effective_date"]})),
                stated_source_date=d.get("stated_effective_date"),
                start=start, end=end,
                has_numeric=bool(in_chunk),
                numeric_illustrative_only=bool(in_chunk) and all(f["illustrative"] for f in in_chunk),
                plan_label_source=plan_source,
            ))

        for piece in pieces:
            if batch and _words(" ".join(p[0] for p in batch)) + _words(piece[0]) > TARGET_WORDS:
                emit(batch)
                batch = []
            batch.append(piece)
        emit(batch)
    return chunks
