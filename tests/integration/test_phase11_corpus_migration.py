"""Phase 11: versioned, non-destructive corpus + index migration for an existing volume.

SYNTHETIC corpus on reserved ``.test`` hosts (tests/fixtures/phase3_corpus.py); no network. The
"existing volume" holds a base corpus without one source; the plan pins that source and the
target index built from the full registry.
"""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from fixtures.phase3_corpus import PAGES, REGISTRY, make_fetcher, make_transport
from groww_capstone.config import load_settings
from groww_capstone.jobs import corpus_migrate as cm
from groww_capstone.knowledge.embeddings import HashingEmbedder
from groww_capstone.knowledge.index import build_index, load_index
from groww_capstone.knowledge.ingestion import ingest_all
from groww_capstone.knowledge.snapshots import SnapshotStore
from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.storage.factory import open_storage

NEW = "syn-gamma-direct"
SOURCE_TABLES = {"sources", "source_revisions", "source_fetch_attempts"}


def _registry(exclude: str | None = None) -> SourceRegistry:
    data = copy.deepcopy(REGISTRY)
    if exclude:
        data["sources"] = [s for s in data["sources"] if s["source_id"] != exclude]
    return SourceRegistry.model_validate(data)


def _settings(root: Path):  # type: ignore[no-untyped-def]
    return load_settings(runtime_data_dir=root, database_url=f"sqlite:///{(root / 'demo.db').as_posix()}")


def _build(root: Path, registry: SourceRegistry, pages: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    settings = _settings(root)
    storage = open_storage(settings)
    store = SnapshotStore(settings.snapshot_dir)
    with make_fetcher(registry, make_transport(pages)) as f:
        ingest_all(registry, fetcher=f, storage=storage, store=store)
    build_index(settings.index_dir, registry=registry, storage=storage, store=store,
                embedder=HashingEmbedder())
    return settings, storage, store


def _plan(target_root: Path, registry: SourceRegistry, base_manifest: dict[str, Any]) -> dict:
    settings, storage, _ = _build(target_root, registry)
    m = load_index(settings.index_dir, registry=registry).manifest
    base_ids = {s["source_id"] for s in base_manifest["sources"]}
    view = lambda mm: {  # noqa: E731
        "total_chunks": mm["total_chunks"], "chunks_sha256": mm["files"]["chunks.jsonl"]["sha256"],
        "sources": [{k: s[k] for k in ("source_id", "revision", "snapshot_sha256")}
                    for s in mm["sources"]]}
    pinned = [{"source_id": s["source_id"], "official_url": registry.require(s["source_id"]).official_url,
               "revision": s["revision"], "content_sha256": s["snapshot_sha256"]}
              for s in m["sources"] if s["source_id"] not in base_ids]
    storage.close()
    return {"plan_format": 1, "plan_id": "corpus-test-v2", "registry_version": registry.version,
            "base_index": view(base_manifest), "target_index": view(m), "pinned_sources": pinned}


def _fingerprint(db_path: Path) -> dict[str, list[str]]:
    con = sqlite3.connect(db_path)
    out = {}
    for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' "
                            "AND name NOT LIKE 'sqlite_%'"):
        out[t] = sorted(json.dumps([str(v) for v in r]) for r in con.execute(f'SELECT * FROM "{t}"'))
    con.close()
    return out


@pytest.fixture
def volume(tmp_path: Path, clean_env: Path):  # type: ignore[no-untyped-def]
    base_reg = _registry(exclude=NEW)
    settings, storage, store = _build(tmp_path / "vol", base_reg)
    base_manifest = load_index(settings.index_dir, registry=base_reg).manifest
    full = _registry()
    plan = _plan(tmp_path / "target", full, base_manifest)
    yield {"settings": settings, "storage": storage, "store": store, "registry": full,
           "plan": plan, "db": tmp_path / "vol" / "demo.db"}
    storage.close()


def _apply(v: dict, transport: httpx.BaseTransport | None = None, **kw: Any) -> dict:
    return cm.apply(v["plan"], settings=v["settings"], registry=v["registry"],
                    storage=v["storage"], store=v["store"],
                    fetcher_factory=lambda: make_fetcher(v["registry"], transport or make_transport()),
                    embedder_factory=HashingEmbedder, **kw)


def _manifest_sha(v: dict) -> str:
    return hashlib.sha256((v["settings"].index_dir / "manifest.json").read_bytes()).hexdigest()


def test_apply_adds_pinned_source_rebuilds_index_and_preserves_everything_else(volume) -> None:
    before = _fingerprint(volume["db"])
    out = _apply(volume)
    assert out["result"] == "applied"
    after = _fingerprint(volume["db"])
    for table in before:
        if table in SOURCE_TABLES:
            if table != "sources":  # append-only tables: every old row is still there
                assert set(before[table]) <= set(after[table])
        else:
            assert before[table] == after[table], table
    idx = load_index(volume["settings"].index_dir, registry=volume["registry"])
    assert idx.manifest["files"]["chunks.jsonl"]["sha256"] == \
        volume["plan"]["target_index"]["chunks_sha256"]
    assert any(c.source_id == NEW for c in idx.chunks)
    # backups exist before any write
    db_bak, idx_bak = cm._backup_paths(volume["settings"], "corpus-test-v2")
    assert db_bak.is_file() and idx_bak.is_dir()


def test_repeated_apply_is_a_no_op_without_fetch_or_rebuild(volume) -> None:
    assert _apply(volume)["result"] == "applied"
    sha = _manifest_sha(volume)
    rows = _fingerprint(volume["db"])

    def explode(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no network on an applied plan")

    out = _apply(volume, httpx.MockTransport(explode))
    assert out["result"] == "already_applied"
    assert _manifest_sha(volume) == sha and _fingerprint(volume["db"]) == rows
    history = cm.read_state(volume["settings"])
    assert [e["result"] for e in history] == ["applied"]  # no duplicate history entries


def test_changed_page_content_is_never_stored_and_index_stays_unchanged(volume) -> None:
    sha = _manifest_sha(volume)
    pages = dict(PAGES)
    pages["/funds/gamma/direct"] = pages["/funds/gamma/direct"].replace("Gamma", "Gamma (changed)")
    out = _apply(volume, make_transport(pages))
    assert out["result"] == "incomplete_index_unchanged"
    assert out["outcomes"][0]["reason_code"] == "content_changed_since_pin"
    assert volume["storage"].sources.latest_revision(NEW) is None
    assert _manifest_sha(volume) == sha


def test_network_failure_is_partial_and_retried_on_next_start(volume) -> None:
    sha = _manifest_sha(volume)
    out = _apply(volume, make_transport(status={"/funds/gamma/direct": 503}))
    assert out["result"] == "incomplete_index_unchanged" and _manifest_sha(volume) == sha
    assert _apply(volume)["result"] == "applied"


def test_base_corpus_mismatch_is_refused_before_any_write(volume) -> None:
    plan = copy.deepcopy(volume["plan"])
    first = next(s for s in plan["target_index"]["sources"] if s["source_id"] != NEW)
    first["snapshot_sha256"] = "0" * 64
    volume["plan"] = plan
    before = _fingerprint(volume["db"])
    out = _apply(volume)
    assert out["result"] == "refused_base_corpus_mismatch"
    assert _fingerprint(volume["db"]) == before
    db_bak, idx_bak = cm._backup_paths(volume["settings"], "corpus-test-v2")
    assert not db_bak.exists() and not idx_bak.exists()


def test_unverified_rebuild_restores_the_previous_index(volume) -> None:
    sha = _manifest_sha(volume)
    plan = copy.deepcopy(volume["plan"])
    plan["target_index"]["chunks_sha256"] = "f" * 64  # the rebuilt index can never match
    volume["plan"] = plan
    out = _apply(volume)
    assert out["result"] == "failed_index_restored"
    assert _manifest_sha(volume) == sha
    load_index(volume["settings"].index_dir, registry=volume["registry"])  # still loads


def test_rollback_holds_the_plan_until_resume(volume) -> None:
    sha = _manifest_sha(volume)
    assert _apply(volume)["result"] == "applied"
    assert cm.rollback(volume["plan"], settings=volume["settings"])["result"] == "rolled_back"
    assert _manifest_sha(volume) == sha
    assert _apply(volume)["result"] == "held_after_rollback"
    assert _manifest_sha(volume) == sha
    assert _apply(volume, resume=True)["result"] == "applied"
    assert _apply(volume)["result"] == "already_applied"


def test_shipped_plan_matches_the_shipped_registry_and_contains_no_source_text() -> None:
    from groww_capstone.knowledge.source_registry import default_registry_path, load_registry

    registry = load_registry(default_registry_path())
    plan = cm.load_plan(cm.DEFAULT_PLAN, registry)
    assert len(plan["pinned_sources"]) == 28
    assert plan["base_index"]["total_chunks"] == 85
    raw = cm.DEFAULT_PLAN.read_text(encoding="utf-8")
    assert "canonical_text" not in raw and "blocks" not in raw and "embed_text" not in raw
    seed = json.loads((cm.ROOT / "deploy" / "seed" / "index" / "manifest.json")
                      .read_text(encoding="utf-8"))
    assert plan["base_index"]["chunks_sha256"] == seed["files"]["chunks.jsonl"]["sha256"]
