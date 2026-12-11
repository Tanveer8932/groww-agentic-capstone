"""NumPy retrieval index: ``chunks.jsonl`` + ``embeddings.npy`` + ``manifest.json`` (Phase 3).

Row N of ``embeddings.npy`` is line N of ``chunks.jsonl``. Pattern adapted from
``Nutrition Assistant/backend/app/rag/index.py`` (artifact layout, manifest file hashes, exact
cosine search); provenance fields and integrity checks are specific to this project.

* **Deterministic build**: sources sorted by ID, chunk order from the chunker, LF line endings.
* **Controlled rebuild**: the new index is written to a staging directory, verified, then swapped
  in; a failed build leaves the previous index untouched.
* **Integrity**: file hashes, shape/dtype/finite/unit-norm checks, unique chunk IDs, registry
  membership, scheme/plan consistency with the registry, and (``verify_against_sources``) snapshot
  hash + text-offset agreement with the stored snapshots.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from groww_capstone.errors import AppError, ErrorCode
from groww_capstone.knowledge.chunking import CHUNKER_VERSION, Chunk, chunk_snapshot
from groww_capstone.knowledge.embeddings import Embedder
from groww_capstone.knowledge.extraction import EXTRACTOR_VERSION
from groww_capstone.knowledge.snapshots import Snapshot, SnapshotIntegrityError, SnapshotStore
from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.models.enums import VerificationStatus
from groww_capstone.storage.repositories import Storage
from groww_capstone.timeutils import isoformat_utc, utc_now

INDEX_FORMAT = 1
CHUNKS_FILE, EMBEDDINGS_FILE, MANIFEST_FILE = "chunks.jsonl", "embeddings.npy", "manifest.json"
NORM_TOLERANCE = 1e-3


class IndexIntegrityError(AppError):
    code = ErrorCode.VALIDATION_FAILED
    public_message = "The retrieval index is missing or failed its integrity check."


class EmptyCorpusError(AppError):
    code = ErrorCode.VALIDATION_FAILED
    public_message = "No verified official source snapshot is available to index."


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def serialize_chunks(chunks: list[Chunk]) -> bytes:
    return "".join(json.dumps(c.as_dict(), ensure_ascii=False, sort_keys=True) + "\n"
                   for c in chunks).encode("utf-8")


@dataclass
class LoadedIndex:
    chunks: list[Chunk]
    vectors: np.ndarray
    manifest: dict[str, Any]

    def __len__(self) -> int:
        return len(self.chunks)

    def by_id(self, chunk_id: str) -> Chunk | None:
        return next((c for c in self.chunks if c.chunk_id == chunk_id), None)

    def source_meta(self, source_id: str) -> dict[str, Any] | None:
        return next((s for s in self.manifest["sources"] if s["source_id"] == source_id), None)


def _validate(chunks: list[Chunk], vectors: np.ndarray, dims: int,
              registry: SourceRegistry | None) -> None:
    if vectors.ndim != 2 or vectors.shape[0] != len(chunks) or vectors.shape[1] != dims:
        raise IndexIntegrityError(details={"reason_code": 1})
    if vectors.dtype != np.float32 or not np.isfinite(vectors).all():
        raise IndexIntegrityError(details={"reason_code": 2})
    if len(chunks):
        norms = np.linalg.norm(vectors.astype(np.float64), axis=1)
        if np.abs(norms - 1.0).max() > NORM_TOLERANCE:
            raise IndexIntegrityError(details={"reason_code": 3})
    ids = [c.chunk_id for c in chunks]
    if len(ids) != len(set(ids)):
        raise IndexIntegrityError(details={"reason_code": 4})
    if registry is not None:
        for c in chunks:
            src = registry.get(c.source_id)
            if src is None or src.official_url != c.source_url:
                raise IndexIntegrityError(details={"reason_code": 5})
            if src.scheme_id != c.scheme_id or src.plan_type.value != c.plan_type:
                raise IndexIntegrityError(details={"reason_code": 6})


def collect_snapshots(registry: SourceRegistry, storage: Storage,
                      store: SnapshotStore) -> list[tuple[Snapshot, dict[str, Any]]]:
    """Latest snapshot of every registered source that is verified or stale (hash-verified)."""
    out = []
    for source in sorted(registry.sources, key=lambda s: s.source_id):
        record = storage.sources.get(source.source_id)
        rev = storage.sources.latest_revision(source.source_id)
        if record is None or rev is None or rev.snapshot_relpath is None:
            continue
        if record.verification_status not in (VerificationStatus.VERIFIED, VerificationStatus.STALE):
            continue
        snap = store.load(rev.snapshot_relpath, expected_sha256=rev.content_sha256)
        out.append((snap, {
            "source_id": source.source_id, "revision": rev.revision,
            "snapshot_sha256": rev.content_sha256, "snapshot_relpath": rev.snapshot_relpath,
            "last_checked_at": isoformat_utc(rev.last_checked_at),
            "verification_status": record.verification_status.value,
            "extraction_status": rev.extraction_status, "flags": list(rev.flags),
            "stated_effective_date": rev.effective_date.isoformat() if rev.effective_date else None,
        }))
    return out


def build_index(
    out_dir: Path, *, registry: SourceRegistry, storage: Storage, store: SnapshotStore,
    embedder: Embedder, built_at: datetime | None = None, library_versions: dict[str, str | None]
    | None = None,
) -> dict[str, Any]:
    snapshots = collect_snapshots(registry, storage, store)
    if not snapshots:
        raise EmptyCorpusError()
    chunks: list[Chunk] = []
    for snap, _ in snapshots:
        chunks.extend(chunk_snapshot(snap))
    vectors = np.ascontiguousarray(embedder.embed_passages([c.embed_text for c in chunks]),
                                   dtype=np.float32)
    _validate(chunks, vectors, embedder.dimensions, registry)

    staging = out_dir.with_name(out_dir.name + ".staging")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    chunk_bytes = serialize_chunks(chunks)
    (staging / CHUNKS_FILE).write_bytes(chunk_bytes)
    np.save(staging / EMBEDDINGS_FILE, vectors, allow_pickle=False)
    manifest = {
        "index_format": INDEX_FORMAT,
        "built_at": isoformat_utc(built_at or utc_now()),
        "embedder": embedder.name,
        "dimensions": embedder.dimensions,
        "library_versions": library_versions or {},
        "extractor_version": EXTRACTOR_VERSION,
        "chunker_version": CHUNKER_VERSION,
        "total_chunks": len(chunks),
        "sources": [meta for _, meta in snapshots],
        "rows_correspond_to": f"row N of {EMBEDDINGS_FILE} is line N of {CHUNKS_FILE}",
        "files": {
            CHUNKS_FILE: {"sha256": _sha(chunk_bytes), "bytes": len(chunk_bytes)},
            EMBEDDINGS_FILE: {"sha256": _sha((staging / EMBEDDINGS_FILE).read_bytes())},
        },
    }
    (staging / MANIFEST_FILE).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                                         encoding="utf-8", newline="\n")
    load_index(staging, registry=registry)  # verify before swapping in
    previous = out_dir.with_name(out_dir.name + ".previous")
    if previous.exists():
        shutil.rmtree(previous)
    if out_dir.exists():
        out_dir.rename(previous)
    staging.rename(out_dir)
    if previous.exists():
        shutil.rmtree(previous)
    return manifest


def load_index(path: Path, *, registry: SourceRegistry | None = None) -> LoadedIndex:
    try:
        manifest = json.loads((path / MANIFEST_FILE).read_text(encoding="utf-8"))
        chunk_bytes = (path / CHUNKS_FILE).read_bytes()
        emb_bytes = (path / EMBEDDINGS_FILE).read_bytes()
    except (OSError, ValueError):
        raise IndexIntegrityError() from None
    try:
        if manifest.get("index_format") != INDEX_FORMAT:
            raise IndexIntegrityError(details={"reason_code": 7})
        if _sha(chunk_bytes) != manifest["files"][CHUNKS_FILE]["sha256"]:
            raise IndexIntegrityError(details={"reason_code": 8})
        if _sha(emb_bytes) != manifest["files"][EMBEDDINGS_FILE]["sha256"]:
            raise IndexIntegrityError(details={"reason_code": 9})
        chunks = [Chunk.from_dict(json.loads(line))
                  for line in chunk_bytes.decode("utf-8").splitlines() if line]
        vectors = np.load(path / EMBEDDINGS_FILE, allow_pickle=False)
    except IndexIntegrityError:
        raise
    except (KeyError, TypeError, ValueError, OSError):
        raise IndexIntegrityError(details={"reason_code": 10}) from None
    if manifest.get("total_chunks") != len(chunks):
        raise IndexIntegrityError(details={"reason_code": 11})
    _validate(chunks, vectors, int(manifest["dimensions"]), registry)
    return LoadedIndex(chunks, vectors, manifest)


def verify_against_sources(index: LoadedIndex, storage: Storage,
                           store: SnapshotStore) -> dict[str, Any]:
    """Check each indexed source against its stored snapshot and the latest DB revision."""
    report: dict[str, Any] = {"ok": True, "sources": []}
    for meta in index.manifest["sources"]:
        sid = meta["source_id"]
        entry = {"source_id": sid, "revision": meta["revision"], "snapshot_ok": False,
                 "offsets_ok": False, "is_latest_revision": False}
        try:
            snap = store.load(meta["snapshot_relpath"], expected_sha256=meta["snapshot_sha256"])
            entry["snapshot_ok"] = True
            text = snap.canonical_text
            entry["offsets_ok"] = all(
                all(part in text[c.start:c.end + 1] for part in c.text.split("\n"))
                for c in index.chunks if c.source_id == sid
            )
        except SnapshotIntegrityError:
            pass
        latest = storage.sources.latest_revision(sid)
        entry["is_latest_revision"] = bool(latest and latest.revision == meta["revision"])
        if not (entry["snapshot_ok"] and entry["offsets_ok"]):
            report["ok"] = False
        report["sources"].append(entry)
    report["index_outdated"] = not all(s["is_latest_revision"] for s in report["sources"])
    return report
