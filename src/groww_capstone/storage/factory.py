"""Open storage from settings. SQLite is implemented; PostgreSQL is planned (Phase 10)."""

from __future__ import annotations

from groww_capstone.config import Settings
from groww_capstone.storage.db import open_database
from groww_capstone.storage.repositories import Storage


def open_storage(settings: Settings, *, migrate: bool = True) -> Storage:
    settings.resolved_runtime_dir.mkdir(parents=True, exist_ok=True)
    return Storage(open_database(settings.resolved_database_url, migrate=migrate))
