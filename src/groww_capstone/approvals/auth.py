"""Operator authentication for approval decisions (Phase 7).

* Operator credentials are configured as ``OPERATOR_ACCOUNTS`` (``SecretStr``): comma-separated
  ``operator_id:pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>`` entries. Only PBKDF2 hashes are
  configured; plaintext passwords are never stored or logged.
* :meth:`OperatorAuthenticator.login` verifies a password in constant time and creates a
  **server-side session** (``operator_sessions``; only the SHA-256 of the opaque token is stored).
  Streamlit keeps only the opaque token; every state-changing call re-resolves it against the
  database (expiry and revocation), so ``st.session_state`` alone never authorizes anything.
* Repeated failures lock the operator out for :data:`LOCKOUT_WINDOW` (``operator_auth_events``).
* :class:`AuthenticatedOperator` can only be created by this module (private construction token),
  so service methods cannot receive a client-supplied identity by accident.
* Test operators (``operator_kind = test_operator``) exist only when an authenticator is built
  explicitly with test accounts (automated tests and isolated evaluation databases). Their
  approver IDs carry the ``test-operator:`` prefix and production paths refuse them.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from groww_capstone.config import Settings
from groww_capstone.errors import ApprovalError, ErrorCode
from groww_capstone.logging import log_event
from groww_capstone.models.common import new_id, sha256_text
from groww_capstone.storage.db import Database
from groww_capstone.timeutils import isoformat_utc, parse_utc, utc_now

_log = logging.getLogger(__name__)
_IDENTITY_TOKEN = object()

OPERATOR_ID_RE = re.compile(r"^[a-z][a-z0-9_.\-]{1,47}$")
PBKDF2_ITERATIONS = 310_000
MIN_PASSWORD_LENGTH = 12
LOCKOUT_WINDOW = timedelta(minutes=15)
OPERATOR_PREFIX = "operator:"
TEST_OPERATOR_PREFIX = "test-operator:"


class AuthenticationError(ApprovalError):
    code = ErrorCode.APPROVAL_INVALID
    public_message = "Operator authentication failed."


def hash_password(password: str, *, iterations: int = PBKDF2_ITERATIONS,
                  salt: bytes | None = None) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AuthenticationError(f"Operator passwords need at least {MIN_PASSWORD_LENGTH} characters.")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, iterations, salt_hex, hash_hex = encoded.split("$")
        if scheme != "pbkdf2_sha256" or int(iterations) < 100_000:
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex),
                                     int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), hash_hex)


@dataclass(frozen=True)
class OperatorAccount:
    operator_id: str
    password_hash: str = field(repr=False)
    kind: str = "operator"  # operator | test_operator


def parse_operator_accounts(raw: str | None) -> dict[str, OperatorAccount]:
    """Parse ``OPERATOR_ACCOUNTS``. Invalid entries raise without echoing their content."""
    accounts: dict[str, OperatorAccount] = {}
    for entry in (raw or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        op_id, sep, encoded = entry.partition(":")
        op_id = op_id.strip().lower()
        if not sep or not OPERATOR_ID_RE.match(op_id) or not encoded.startswith("pbkdf2_sha256$"):
            raise AuthenticationError("OPERATOR_ACCOUNTS contains an invalid entry.")
        if op_id in accounts:
            raise AuthenticationError("OPERATOR_ACCOUNTS contains a duplicate operator.")
        accounts[op_id] = OperatorAccount(op_id, encoded.strip())
    return accounts


@dataclass(frozen=True)
class AuthenticatedOperator:
    """An operator identity resolved from a valid server-side session. Construct only via
    :class:`OperatorAuthenticator`."""

    operator_id: str
    kind: str  # operator | test_operator
    session_id: str
    expires_at: datetime
    _token: object = field(repr=False, compare=False, default=None)

    def __post_init__(self) -> None:
        if self._token is not _IDENTITY_TOKEN:
            raise TypeError("AuthenticatedOperator can only be created by OperatorAuthenticator")

    @property
    def is_test(self) -> bool:
        return self.kind == "test_operator"

    @property
    def approver_id(self) -> str:
        return (TEST_OPERATOR_PREFIX if self.is_test else OPERATOR_PREFIX) + self.operator_id


class OperatorAuthenticator:
    """Verifies operator credentials and resolves server-side sessions."""

    def __init__(self, db: Database, accounts: Mapping[str, OperatorAccount], *,
                 session_ttl: timedelta = timedelta(minutes=60), lockout_threshold: int = 5,
                 now: Callable[[], datetime] = utc_now) -> None:
        self._db = db
        self._accounts = dict(accounts)
        self._ttl = session_ttl
        self._lockout = lockout_threshold
        self._now = now

    @classmethod
    def from_settings(cls, settings: Settings, db: Database) -> OperatorAuthenticator:
        raw = settings.operator_accounts.get_secret_value() if settings.operator_accounts else None
        return cls(db, parse_operator_accounts(raw),
                   session_ttl=timedelta(minutes=settings.operator_session_ttl_minutes),
                   lockout_threshold=settings.operator_lockout_threshold)

    @classmethod
    def for_tests(cls, db: Database, credentials: Mapping[str, str], *,
                  now: Callable[[], datetime] = utc_now,
                  session_ttl: timedelta = timedelta(minutes=60)) -> OperatorAuthenticator:
        """Isolated test operators (automated tests and evaluation databases only)."""
        accounts = {op: OperatorAccount(op, hash_password(pw, iterations=100_000,
                                                          salt=sha256_text(op).encode()[:16]),
                                        kind="test_operator")
                    for op, pw in credentials.items()}
        return cls(db, accounts, now=now, session_ttl=session_ttl)

    @property
    def configured(self) -> bool:
        return bool(self._accounts)

    def operator_ids(self) -> list[str]:
        return sorted(self._accounts)

    # ------------------------------------------------------------------ login / logout
    def _event(self, conn, operator_id: str, outcome: str, at: str) -> None:  # type: ignore[no-untyped-def]
        conn.execute("INSERT INTO operator_auth_events (event_id, operator_id, outcome, created_at)"
                     " VALUES (?,?,?,?)", (new_id("oae"), operator_id[:64], outcome, at))

    def login(self, operator_id: str, password: str) -> str:
        """Return an opaque session token. Raises :class:`AuthenticationError` (no detail on
        whether the operator exists)."""
        op_id = (operator_id or "").strip().lower()
        now = self._now()
        at = isoformat_utc(now)
        account = self._accounts.get(op_id) if OPERATOR_ID_RE.match(op_id or "") else None
        failure: str | None = None
        token = session_id = ""
        # failure events are committed (not rolled back with an exception) so lockout counts them
        with self._db.transaction() as conn:
            if account is not None:
                since = isoformat_utc(now - LOCKOUT_WINDOW)
                fails = conn.execute(
                    "SELECT COUNT(*) FROM operator_auth_events WHERE operator_id = ? AND"
                    " outcome IN ('login_failed','locked_out') AND created_at >= ?",
                    (op_id, since)).fetchone()[0]
                if fails >= self._lockout:
                    self._event(conn, op_id, "locked_out", at)
                    failure = "locked_out"
            if failure is None:
                ok = account is not None and verify_password(password or "",
                                                             account.password_hash)
                if not ok:
                    if account is not None:
                        self._event(conn, op_id, "login_failed", at)
                    failure = "failed"
                else:
                    assert account is not None
                    token = secrets.token_urlsafe(32)
                    session_id = new_id("ses")
                    conn.execute(
                        "INSERT INTO operator_sessions (session_id, token_sha256, operator_id,"
                        " operator_kind, auth_method, created_at, expires_at)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (session_id, sha256_text(token), op_id, account.kind,
                         "test_credential" if account.kind == "test_operator"
                         else "password_pbkdf2", at, isoformat_utc(now + self._ttl)))
                    self._event(conn, op_id, "login_succeeded", at)
        if failure is not None:
            log_event(_log, "approval.login", outcome=failure)
            raise AuthenticationError("Too many failed attempts; try again later."
                                      if failure == "locked_out" else None)
        assert account is not None
        log_event(_log, "approval.login", outcome="succeeded", session_id=session_id,
                  operator_kind=account.kind)
        return token

    def resolve(self, token: str | None) -> AuthenticatedOperator:
        """Resolve an opaque session token to an operator, or raise."""
        if not token or not isinstance(token, str) or len(token) > 200:
            raise AuthenticationError("Operator sign-in is required.")
        rows = self._db.query("SELECT * FROM operator_sessions WHERE token_sha256 = ?",
                              (sha256_text(token),))
        if not rows:
            raise AuthenticationError("Operator sign-in is required.")
        r = rows[0]
        expires = parse_utc(r["expires_at"])
        if r["revoked_at"] is not None or expires <= self._now():
            raise AuthenticationError("The operator session has expired; sign in again.")
        account = self._accounts.get(r["operator_id"])
        if account is None or account.kind != r["operator_kind"]:
            raise AuthenticationError("The operator account is no longer configured.")
        return AuthenticatedOperator(r["operator_id"], r["operator_kind"], r["session_id"],
                                     expires, _IDENTITY_TOKEN)

    def require_active(self, operator: AuthenticatedOperator) -> None:
        """Re-check (inside a decision) that the operator's session is still valid."""
        rows = self._db.query("SELECT revoked_at, expires_at FROM operator_sessions"
                              " WHERE session_id = ?", (operator.session_id,))
        if (not rows or rows[0]["revoked_at"] is not None
                or parse_utc(rows[0]["expires_at"]) <= self._now()
                or operator.operator_id not in self._accounts):
            raise AuthenticationError("The operator session has expired; sign in again.")

    def logout(self, token: str | None) -> None:
        if not token:
            return
        with self._db.transaction() as conn:
            row = conn.execute("SELECT session_id, operator_id FROM operator_sessions WHERE"
                               " token_sha256 = ? AND revoked_at IS NULL",
                               (sha256_text(token),)).fetchone()
            if row is None:
                return
            at = isoformat_utc(self._now())
            conn.execute("UPDATE operator_sessions SET revoked_at = ? WHERE session_id = ?",
                         (at, row["session_id"]))
            self._event(conn, row["operator_id"], "logout", at)
