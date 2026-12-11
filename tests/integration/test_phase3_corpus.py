"""Phase 3: ingestion → snapshots → chunks → index → hybrid retrieval (offline, SYNTHETIC).

These tests use synthetic pages and a hashing embedder. They verify mechanics and safety, not
retrieval quality; real-source retrieval quality is measured separately (eval/).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from fixtures.phase3_corpus import PAGES, REGISTRY, build_synthetic_corpus, make_fetcher, make_transport
from groww_capstone.knowledge.chunking import chunk_snapshot
from groww_capstone.knowledge.coverage import coverage_report, effective_verification
from groww_capstone.knowledge.embeddings import HashingEmbedder
from groww_capstone.knowledge.index import (
    EmptyCorpusError,
    IndexIntegrityError,
    build_index,
    load_index,
    verify_against_sources,
)
from groww_capstone.knowledge.ingestion import ingest_all, ingest_source
from groww_capstone.knowledge.retrieval import HybridRetriever, RetrievalError, RetrievalFilter
from groww_capstone.knowledge.snapshots import SnapshotIntegrityError, SnapshotStore
from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.models.enums import FetchStatus, VerificationStatus
from groww_capstone.storage.repositories import Storage, current_revision_order


@pytest.fixture
def corpus(tmp_path: Path, storage: Storage):
    return build_synthetic_corpus(tmp_path, storage)


# ------------------------------------------------------------------ ingestion and status
def test_ingestion_status_metadata_is_accurate(corpus) -> None:
    st = corpus.storage
    alpha = st.sources.get("syn-alpha-direct")
    assert alpha.verification_status is VerificationStatus.VERIFIED
    assert alpha.fetch_status is FetchStatus.FETCHED and alpha.revision == 1
    assert alpha.corpus_origin.value == "reconstructed_replacement"
    assert alpha.scheme_id == "syn-alpha" and alpha.plan_type.value == "direct"
    assert alpha.effective_date is None  # a fetch date is never an effective date
    blocked = st.sources.get("syn-edu-blocked")
    assert blocked.verification_status is VerificationStatus.FAILED
    assert blocked.fetch_status is FetchStatus.ACCESS_DENIED and blocked.revision == 0
    attempt = st.sources.fetch_attempts("syn-edu-blocked")[0]
    assert attempt.http_status == 403 and attempt.reason_code == "http_403"


def test_unchanged_content_keeps_revision_changed_content_creates_one(corpus, tmp_path) -> None:
    reg, st, store = corpus.registry, corpus.storage, corpus.store
    src = reg.require("syn-alpha-direct")
    with make_fetcher(reg) as f:
        same = ingest_source(src, fetcher=f, storage=st, store=store)
    assert same.revision == 1 and not same.new_revision
    changed = dict(PAGES)
    changed["/funds/alpha/direct"] = PAGES["/funds/alpha/direct"].replace("₹ 500", "₹ 1500")
    with make_fetcher(reg, make_transport(changed)) as f:
        new = ingest_source(src, fetcher=f, storage=st, store=store)
    assert new.revision == 2 and new.new_revision
    with make_fetcher(reg) as f:  # content reverts: the earlier revision becomes current again
        back = ingest_source(src, fetcher=f, storage=st, store=store)
    assert back.revision == 1 and st.sources.latest_revision(src.source_id).revision == 1


def test_identical_check_timestamps_resolve_to_last_confirmed_revision(corpus) -> None:
    """Phase 9 regression: a new revision and a revert in the same clock tick.

    Both ingests use the *same* ``now``, reproducing the Windows timestamp tie deterministically.
    The revision confirmed by the later check must be current, and the immutable revision rows
    (hash, snapshot path) must be untouched."""
    reg, st, store = corpus.registry, corpus.storage, corpus.store
    src = reg.require("syn-alpha-direct")
    rev1_before = st.sources.latest_revision(src.source_id)
    tick = rev1_before.last_checked_at + timedelta(minutes=5)  # one shared, later clock tick
    changed = dict(PAGES)
    changed["/funds/alpha/direct"] = PAGES["/funds/alpha/direct"].replace("₹ 500", "₹ 1500")
    with make_fetcher(reg, make_transport(changed)) as f:
        new = ingest_source(src, fetcher=f, storage=st, store=store, now=tick)
    assert new.revision == 2 and st.sources.latest_revision(src.source_id).revision == 2
    with make_fetcher(reg) as f:  # revert, identical timestamp
        back = ingest_source(src, fetcher=f, storage=st, store=store, now=tick)
    assert back.revision == 1 and not back.new_revision
    latest = st.sources.latest_revision(src.source_id)
    assert latest.revision == 1 and latest.last_checked_at == tick
    rev2 = st.sources.revision_by_hash(src.source_id, _hash_of_rev(st, src.source_id, 2))
    assert rev2.last_checked_at == tick  # genuine tie: both rows share the timestamp
    # immutability: revision 1 content hash and snapshot path unchanged by the touch
    assert latest.content_sha256 == rev1_before.content_sha256
    assert latest.snapshot_relpath == rev1_before.snapshot_relpath
    # and the opposite order in the same tick picks revision 2 again
    with make_fetcher(reg, make_transport(changed)) as f:
        ingest_source(src, fetcher=f, storage=st, store=store, now=tick)
    assert st.sources.latest_revision(src.source_id).revision == 2
    assert st.sources.max_revision(src.source_id) == 2  # no duplicate revision created
    # the canonical-explainer currency subquery uses the same ordering
    row = st.db.query(
        "SELECT (SELECT r2.revision FROM source_revisions r2 WHERE r2.source_id = ?"
        f" ORDER BY {current_revision_order('r2')} LIMIT 1) AS cur", (src.source_id,))[0]
    assert row["cur"] == 2


def _hash_of_rev(st: Storage, source_id: str, revision: int) -> str:
    return st.db.query("SELECT content_sha256 FROM source_revisions WHERE source_id = ? AND"
                       " revision = ?", (source_id, revision))[0]["content_sha256"]


def test_failed_refetch_marks_previously_verified_source_stale(corpus) -> None:
    reg, st = corpus.registry, corpus.storage
    with make_fetcher(reg, make_transport(status={"/funds/alpha/direct": 500})) as f:
        out = ingest_source(reg.require("syn-alpha-direct"), fetcher=f, storage=st,
                            store=corpus.store)
    assert out.verification_status is VerificationStatus.STALE
    assert st.sources.get("syn-alpha-direct").verification_status is VerificationStatus.STALE


def test_empty_extraction_is_never_verified(tmp_path: Path, storage: Storage) -> None:
    reg = SourceRegistry.model_validate(REGISTRY)
    pages = dict(PAGES)
    pages["/funds/beta/direct"] = "<html><body><div id='app'></div></body></html>"
    with make_fetcher(reg, make_transport(pages)) as f:
        outcomes = {o.source_id: o for o in ingest_all(
            reg, fetcher=f, storage=storage, store=SnapshotStore(tmp_path / "s"))}
    beta = outcomes["syn-beta-direct"]
    assert beta.fetch_status is FetchStatus.FETCHED
    assert beta.verification_status is VerificationStatus.FAILED and beta.revision is None


def test_freshness_window_marks_old_checks_stale() -> None:
    now = datetime(2026, 12, 6, tzinfo=UTC)
    v = VerificationStatus.VERIFIED
    assert effective_verification(v, now - timedelta(days=3), 30, now) is v
    assert effective_verification(v, now - timedelta(days=31), 30, now) is VerificationStatus.STALE


def test_verified_status_requires_a_stored_revision(storage: Storage) -> None:
    from groww_capstone.errors import StorageConstraintError

    reg = SourceRegistry.model_validate(REGISTRY)
    storage.sources.upsert(reg.require("syn-beta-direct"))
    with pytest.raises(StorageConstraintError):
        storage.sources.set_status("syn-beta-direct", verification_status=VerificationStatus.VERIFIED,
                                   fetch_status=FetchStatus.FETCHED,
                                   attempted_at=datetime.now(UTC))


# ------------------------------------------------------------------ snapshots
def test_snapshot_hash_verification_detects_tampering(corpus) -> None:
    rev = corpus.storage.sources.latest_revision("syn-alpha-direct")
    snap = corpus.store.load(rev.snapshot_relpath, expected_sha256=rev.content_sha256)
    assert snap.content_sha256 == rev.content_sha256
    path = corpus.store.root / rev.snapshot_relpath
    data = json.loads(path.read_text(encoding="utf-8"))
    data["blocks"][-1]["text"] += " Tampered."
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SnapshotIntegrityError):
        corpus.store.load(rev.snapshot_relpath, expected_sha256=rev.content_sha256)


def test_snapshots_hold_no_raw_html_or_personal_data(corpus) -> None:
    for path in corpus.store.root.rglob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert "<script" not in text and "<html" not in text
        assert "@example-regulator.test" not in text and "98765 43210" not in text


# ------------------------------------------------------------------ chunking
def test_chunks_are_deterministic_with_stable_provenance(corpus) -> None:
    rev = corpus.storage.sources.latest_revision("syn-alpha-direct")
    snap = corpus.store.load(rev.snapshot_relpath)
    a, b = chunk_snapshot(snap), chunk_snapshot(snap)
    assert [c.chunk_id for c in a] == [c.chunk_id for c in b]
    assert len({c.chunk_id for c in a}) == len(a)
    for c in a:
        assert c.source_revision == 1 and c.snapshot_sha256 == rev.content_sha256
        for part in c.text.split("\n"):
            assert part in snap.canonical_text[c.start:c.end + 1]


def test_chunks_never_mix_schemes_or_plans_and_keep_conditions(corpus) -> None:
    for c in corpus.index.chunks:
        src = corpus.registry.require(c.source_id)
        assert c.scheme_id == src.scheme_id and c.plan_type == src.plan_type.value
    exit_chunks = [c for c in corpus.index.chunks if c.source_id == "syn-alpha-direct"
                   and "exit_load" in c.topics]
    text = exit_chunks[0].text
    assert "1.00%" in text and "within 1 year" in text and "No Exit Load" in text


# ------------------------------------------------------------------ index
def test_index_manifest_and_integrity(corpus) -> None:
    m = corpus.index.manifest
    assert m["embedder"] == "hashing:256" and m["total_chunks"] == len(corpus.index)
    assert {s["source_id"] for s in m["sources"]} == {
        "syn-alpha-direct", "syn-alpha-regular", "syn-beta-direct", "syn-gamma-direct",
        "syn-edu-kyc"}
    report = verify_against_sources(corpus.index, corpus.storage, corpus.store)
    assert report["ok"] and not report["index_outdated"]


def test_index_build_is_deterministic(corpus, tmp_path) -> None:
    other = tmp_path / "index2"
    build_index(other, registry=corpus.registry, storage=corpus.storage, store=corpus.store,
                embedder=HashingEmbedder(), built_at=datetime(2026, 1, 1, tzinfo=UTC))
    a = (corpus.index_dir / "chunks.jsonl").read_bytes()
    b = (other / "chunks.jsonl").read_bytes()
    assert a == b
    assert np.array_equal(np.load(corpus.index_dir / "embeddings.npy"),
                          np.load(other / "embeddings.npy"))


@pytest.mark.parametrize("target", ["chunks.jsonl", "embeddings.npy", "manifest.json"])
def test_corrupt_index_is_detected(corpus, target) -> None:
    path = corpus.index_dir / target
    data = bytearray(path.read_bytes())
    data[-5] = (data[-5] + 1) % 256
    path.write_bytes(bytes(data))
    with pytest.raises(IndexIntegrityError):
        load_index(corpus.index_dir, registry=corpus.registry)


def test_missing_index_and_empty_corpus(tmp_path, storage) -> None:
    with pytest.raises(IndexIntegrityError):
        load_index(tmp_path / "nope")
    reg = SourceRegistry.model_validate(REGISTRY)
    with pytest.raises(EmptyCorpusError):
        build_index(tmp_path / "idx", registry=reg, storage=storage,
                    store=SnapshotStore(tmp_path / "s"), embedder=HashingEmbedder())


def test_failed_rebuild_leaves_previous_index_intact(corpus, monkeypatch) -> None:
    before = (corpus.index_dir / "manifest.json").read_bytes()

    class Broken(HashingEmbedder):
        def embed_passages(self, texts):  # type: ignore[no-untyped-def]
            return np.full((len(texts), self.dimensions), np.nan, dtype=np.float32)

    with pytest.raises(IndexIntegrityError):
        build_index(corpus.index_dir, registry=corpus.registry, storage=corpus.storage,
                    store=corpus.store, embedder=Broken())
    assert (corpus.index_dir / "manifest.json").read_bytes() == before


# ------------------------------------------------------------------ retrieval
def test_dense_bm25_and_hybrid_scores(corpus) -> None:
    res = corpus.retriever.retrieve("exit load redeemed within 1 year Synthetic Alpha Fund",
                                    top_k=3)
    top = res.hits[0]
    assert "exit_load" in top.chunk.topics
    assert top.bm25 > 0 and -1.0 <= top.dense <= 1.0 and top.rank == 1
    assert res.hits == sorted(res.hits, key=lambda h: -h.hybrid)
    from groww_capstone.config import FusionMethod

    rrf = HybridRetriever(corpus.index, HashingEmbedder(), fusion=FusionMethod.RRF)
    assert "exit_load" in rrf.retrieve("exit load redeemed within 1 year", top_k=1).hits[0].chunk.topics


def test_scheme_and_plan_filters_are_exact(corpus) -> None:
    flt = RetrievalFilter(scheme_ids=frozenset({"syn-beta"}))
    res = corpus.retriever.retrieve("Synthetic Alpha Fund exit load", top_k=10, filters=flt)
    assert res.hits and all(h.chunk.scheme_id == "syn-beta" for h in res.hits)
    flt = RetrievalFilter(scheme_ids=frozenset({"syn-alpha"}), plan_types=frozenset({"regular"}))
    res = corpus.retriever.retrieve("expense ratio", top_k=10, filters=flt)
    assert res.hits and all(h.chunk.plan_type == "regular" for h in res.hits)
    flt = RetrievalFilter(topics=frozenset({"kyc"}))
    assert all("kyc" in h.chunk.topics for h in corpus.retriever.retrieve("documents", filters=flt).hits)


def test_empty_retrieval_and_embedder_mismatch(corpus) -> None:
    res = corpus.retriever.retrieve("exit load", filters=RetrievalFilter(source_ids=frozenset()))
    assert res.hits == [] and res.empty_reason == "no_candidates_after_filter"
    assert corpus.retriever.retrieve("   ").empty_reason == "empty_query"
    with pytest.raises(RetrievalError):
        HybridRetriever(corpus.index, HashingEmbedder(dimensions=128))


def test_coverage_report_levels(corpus) -> None:
    rep = coverage_report(corpus.registry, corpus.index)
    alpha = next(s for s in rep["schemes"] if s["scheme_id"] == "syn-alpha")
    assert alpha["topics"]["exit_load"] == "value_stated"
    assert alpha["topics"]["kyc"] == "general_education_only"
    assert alpha["topics"]["lock_in"] == "unsupported"
    beta = next(s for s in rep["schemes"] if s["scheme_id"] == "syn-beta")
    assert beta["topics"]["expense_ratio"] == "value_unit_not_stated"  # never over-claimed
