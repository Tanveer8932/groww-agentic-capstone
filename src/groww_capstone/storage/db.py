"""SQLite connection handling, explicit transactions, and checksummed migrations.

Pattern adapted from ``dubai-ai-travel-planner`` (versioned SQL schema files); reimplemented with a
``schema_migrations`` table that records each migration's SHA-256 so an edited, already-applied
migration is refused.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from groww_capstone.errors import (
    MigrationError,
    StorageConstraintError,
    StorageError,
    UnsupportedBackendError,
)
from groww_capstone.logging import log_event
from groww_capstone.timeutils import isoformat_utc, utc_now

_log = logging.getLogger(__name__)
_MIGRATION_NAME_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()

    @property
    def foreign_keys_off(self) -> bool:
        """Declared on the first line: ``-- migration-option: foreign_keys_off``."""
        first = self.sql.lstrip().splitlines()[0] if self.sql.strip() else ""
        return first.strip() == "-- migration-option: foreign_keys_off"


def load_migrations() -> list[Migration]:
    package = resources.files("groww_capstone.storage.migrations")
    migrations = []
    for entry in package.iterdir():
        match = _MIGRATION_NAME_RE.match(entry.name)
        if match:
            migrations.append(
                Migration(int(match.group(1)), match.group(2), entry.read_text(encoding="utf-8"))
            )
    migrations.sort(key=lambda m: m.version)
    versions = [m.version for m in migrations]
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError("Migration files are not numbered consecutively.")
    return migrations


def sqlite_path_from_url(url: str) -> Path | str:
    if url.startswith(("postgresql://", "postgres://")):
        raise UnsupportedBackendError(
            "PostgreSQL support is planned (Phase 10); use a sqlite:/// URL for now."
        )
    if not url.startswith("sqlite:///"):
        raise StorageError("Unsupported database URL.")
    path = url.removeprefix("sqlite:///")
    if path == ":memory:":
        return ":memory:"
    return Path(path)


class Database:
    """A single SQLite database with safe defaults.

    * ``isolation_level=None``: no implicit transactions; :meth:`transaction` is explicit.
    * ``PRAGMA foreign_keys=ON`` on every connection, verified.
    * One connection per instance, guarded by a lock (Streamlit reruns are multi-threaded).
    """

    def __init__(self, path: Path | str) -> None:
        self.path = path
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._conn = sqlite3.connect(
                str(path), isolation_level=None, check_same_thread=False, timeout=10.0
            )
        except sqlite3.Error:
            raise StorageError("Could not open the database.") from None
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._in_tx = False
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 10000")
        if isinstance(path, Path):
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
        if self._conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise StorageError("SQLite foreign key enforcement is unavailable.")

    @classmethod
    def from_url(cls, url: str) -> Database:
        return cls(sqlite_path_from_url(url))

    # -------------------------------------------------------------- transactions
    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """``BEGIN IMMEDIATE`` … ``COMMIT``; rolls back on any exception. Not re-entrant by
        design: nested calls join the outer transaction."""
        with self._lock:
            if self._in_tx:
                yield self._conn
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._in_tx = True
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")
            finally:
                self._in_tx = False

    def query(self, sql: str, params: tuple[object, ...] | dict[str, object] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def execute(self, sql: str, params: tuple[object, ...] | dict[str, object] = ()) -> None:
        """Execute one statement inside a transaction (joins an open one)."""
        with self.transaction() as conn:
            conn.execute(sql, params)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -------------------------------------------------------------- migrations
    def schema_version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> list[int]:
        """Apply pending migrations in order, each in its own transaction. Returns applied versions."""
        migrations = load_migrations()
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " version INTEGER PRIMARY KEY, name TEXT NOT NULL,"
                " checksum TEXT NOT NULL, applied_at TEXT NOT NULL)"
            )
            applied = {
                row["version"]: row["checksum"]
                for row in self._conn.execute("SELECT version, checksum FROM schema_migrations")
            }
            for migration in migrations:
                if migration.version in applied and applied[migration.version] != migration.checksum:
                    raise MigrationError(
                        "An applied migration was modified; refusing to continue.",
                        details={"version": migration.version},
                    )
            newly_applied = []
            for migration in migrations:
                if migration.version in applied:
                    continue
                script = (
                    "BEGIN IMMEDIATE;\n"
                    f"{migration.sql}\n"
                    "INSERT INTO schema_migrations (version, name, checksum, applied_at) VALUES "
                    f"({migration.version}, '{migration.name}', '{migration.checksum}', "
                    f"'{isoformat_utc(utc_now())}');\n"
                    f"PRAGMA user_version = {migration.version};\n"
                )
                # Table rebuilds (SQLite's documented 12-step ALTER procedure) need foreign keys
                # off for the duration of that one migration; the result must pass
                # foreign_key_check before it is accepted, and enforcement is always restored.
                fk_off = migration.foreign_keys_off
                try:
                    if fk_off:
                        self._conn.execute("PRAGMA foreign_keys = OFF")
                    self._conn.executescript(script)  # leaves the transaction open
                    if fk_off and self._conn.execute("PRAGMA foreign_key_check").fetchall():
                        self._conn.execute("ROLLBACK")
                        raise MigrationError("Foreign key check failed after a table rebuild.",
                                             details={"version": migration.version})
                    self._conn.execute("COMMIT")
                except sqlite3.Error:
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                    raise MigrationError(details={"version": migration.version}) from None
                finally:
                    if fk_off:
                        self._conn.execute("PRAGMA foreign_keys = ON")
                        if self._conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                            raise StorageError("SQLite foreign key enforcement is unavailable.")
                newly_applied.append(migration.version)
                log_event(_log, "storage.migration_applied", migration=migration.version)
            if self._conn.execute("PRAGMA foreign_key_check").fetchall():
                raise MigrationError("Foreign key check failed after migration.")
        return newly_applied


def translate_integrity_error(exc: sqlite3.IntegrityError) -> StorageConstraintError:
    """Map an IntegrityError to a safe error. SQLite messages name constraints, not values, but
    trigger messages are ours; only known fragments are passed through."""
    text = str(exc)
    for known in (
        "approval binding is immutable",
        "approval is in a terminal state",
        "action authorization does not match an approved content approval",
        "execution requires an approved action authorization",
        "verified source requires a stored revision",
        "weekly run is in a terminal state",
        "weekly run identity is immutable",
        "theme membership belongs to another run",
        "pulse revisions are append-only",
        "explainer revisions are append-only",
        "reply draft decision is final",
        "question decision is final",
        "draft revisions are append-only",
        "operator session is immutable",
        "revision edits are append-only",
        "execution record is immutable",
        "execution status transition is not allowed",
        "UNIQUE constraint failed",
        "FOREIGN KEY constraint failed",
        "CHECK constraint failed",
        "NOT NULL constraint failed",
    ):
        if known in text:
            return StorageConstraintError(f"A storage integrity constraint was violated: {known}.")
    return StorageConstraintError()


def open_database(url: str, *, migrate: bool = True) -> Database:
    db = Database.from_url(url)
    if migrate:
        db.migrate()
    return db
