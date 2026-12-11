"""Per-page runtime helpers: settings, storage, and cached read-only knowledge (Phase 8).

Caches are keyed by the configured index directory so two runtimes (e.g. a demonstration database
and the main runtime, or isolated tests) never share a stale index object.
"""

from __future__ import annotations

from typing import Any

import streamlit as st

from groww_capstone.config import Settings, load_settings
from groww_capstone.errors import AppError
from groww_capstone.logging import configure_logging
from groww_capstone.storage.factory import open_storage
from groww_capstone.storage.repositories import Storage


def settings_or_stop() -> Settings:
    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        return settings
    except AppError as exc:
        st.error(exc.public_message)
        st.stop()
        raise  # unreachable; for type checkers


def storage_or_stop(settings: Settings) -> Storage:
    try:
        return open_storage(settings)
    except AppError as exc:
        st.error(exc.public_message)
        st.stop()
        raise


@st.cache_resource(show_spinner="Loading the official source index…")
def _knowledge(index_dir: str) -> Any:
    from groww_capstone.investor.runtime import load_knowledge
    from groww_capstone.jobs.index import default_embedder

    settings = load_settings()
    return load_knowledge(settings, lambda: default_embedder(settings))


def knowledge(settings: Settings) -> Any:
    return _knowledge(str(settings.index_dir))


@st.cache_resource(show_spinner=False)
def _evidence(index_dir: str) -> Any:
    from groww_capstone.approvals.validation import evidence_loader

    return evidence_loader(load_settings())


def evidence(settings: Settings) -> Any:
    return _evidence(str(settings.index_dir))


@st.cache_resource(show_spinner=False)
def _index_status(index_dir: str) -> tuple[int | None, str | None, Any]:
    from groww_capstone.knowledge.index import IndexIntegrityError, load_index
    from groww_capstone.knowledge.source_registry import default_registry_path, load_registry

    try:
        registry = load_registry(default_registry_path())
    except AppError as exc:
        return None, exc.public_message, None
    try:
        idx = load_index(load_settings().index_dir, registry=registry)
        return len(idx), None, idx
    except IndexIntegrityError as exc:
        return None, exc.public_message, None
    except AppError as exc:
        return None, exc.public_message, None


def index_status(settings: Settings) -> tuple[int | None, str | None, Any]:
    """(chunk count, safe error, loaded index) — verified on load, no embedder needed."""
    return _index_status(str(settings.index_dir))
