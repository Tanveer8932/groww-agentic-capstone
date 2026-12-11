"""Typed application errors with safe public messages.

``str(error)`` always returns the safe public message, never caller-supplied content. Diagnostic
context is limited to an allowlisted ``details`` mapping of codes and counts.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum


class ErrorCode(StrEnum):
    CONFIG_INVALID = "CONFIG_INVALID"
    PRIVACY_UNSAFE_CONTENT = "PRIVACY_UNSAFE_CONTENT"
    PRIVACY_AMBIGUOUS_CONTENT = "PRIVACY_AMBIGUOUS_CONTENT"
    PRIVACY_INPUT_TOO_LARGE = "PRIVACY_INPUT_TOO_LARGE"
    STORAGE_ERROR = "STORAGE_ERROR"
    STORAGE_CONSTRAINT = "STORAGE_CONSTRAINT"
    MIGRATION_ERROR = "MIGRATION_ERROR"
    UNSUPPORTED_BACKEND = "UNSUPPORTED_BACKEND"
    INGESTION_FILE_INVALID = "INGESTION_FILE_INVALID"
    SOURCE_REGISTRY_INVALID = "SOURCE_REGISTRY_INVALID"
    SOURCE_URL_NOT_APPROVED = "SOURCE_URL_NOT_APPROVED"
    APPROVAL_INVALID = "APPROVAL_INVALID"
    WINDOW_INVALID = "WINDOW_INVALID"
    VALIDATION_FAILED = "VALIDATION_FAILED"


_SAFE_DETAIL_TYPES = (bool, int, float, type(None))


class AppError(Exception):
    """Base error. Message is fixed per class or chosen from code-controlled constants."""

    code: ErrorCode = ErrorCode.VALIDATION_FAILED
    public_message: str = "The request could not be completed."

    def __init__(
        self,
        public_message: str | None = None,
        *,
        code: ErrorCode | None = None,
        details: Mapping[str, object] | None = None,
    ) -> None:
        if public_message is not None:
            self.public_message = public_message
        if code is not None:
            self.code = code
        self.details: dict[str, object] = _safe_details(details or {})
        super().__init__(self.public_message)

    def __str__(self) -> str:
        return f"[{self.code}] {self.public_message}"

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code!s})"


def _safe_details(details: Mapping[str, object]) -> dict[str, object]:
    """Keep only identifier-like keys with numeric/bool values or enum-like strings."""
    safe: dict[str, object] = {}
    for key, value in details.items():
        if not (isinstance(key, str) and key.isidentifier() and len(key) <= 64):
            continue
        if isinstance(value, _SAFE_DETAIL_TYPES):
            safe[key] = value
        elif isinstance(value, StrEnum):
            safe[key] = str(value)
        elif isinstance(value, Mapping):
            nested = {
                str(k): v
                for k, v in value.items()
                if isinstance(k, str) and k.replace("_", "").isalnum() and isinstance(v, int)
            }
            safe[key] = nested
    return safe


class ConfigError(AppError):
    code = ErrorCode.CONFIG_INVALID
    public_message = "Application configuration is invalid."


class PrivacyViolationError(AppError):
    """Content contains detectable sensitive data where none is allowed.

    ``details`` holds only category counts, never values or positions.
    """

    code = ErrorCode.PRIVACY_UNSAFE_CONTENT
    public_message = "The content contains sensitive personal or financial identifiers."


class AmbiguousContentError(PrivacyViolationError):
    code = ErrorCode.PRIVACY_AMBIGUOUS_CONTENT
    public_message = "The content could not be safely classified and was rejected."


class InputTooLargeError(PrivacyViolationError):
    code = ErrorCode.PRIVACY_INPUT_TOO_LARGE
    public_message = "The content exceeds the maximum size that can be safely checked."


class StorageError(AppError):
    code = ErrorCode.STORAGE_ERROR
    public_message = "A storage operation failed."


class StorageConstraintError(StorageError):
    code = ErrorCode.STORAGE_CONSTRAINT
    public_message = "A storage integrity constraint was violated."


class MigrationError(StorageError):
    code = ErrorCode.MIGRATION_ERROR
    public_message = "Database migration failed."


class UnsupportedBackendError(StorageError):
    code = ErrorCode.UNSUPPORTED_BACKEND
    public_message = "The configured database backend is not implemented yet."


class IngestionFileError(AppError):
    code = ErrorCode.INGESTION_FILE_INVALID
    public_message = "The review file could not be imported."


class SourceRegistryError(AppError):
    code = ErrorCode.SOURCE_REGISTRY_INVALID
    public_message = "The official source registry is invalid."


class SourceUrlNotApprovedError(SourceRegistryError):
    code = ErrorCode.SOURCE_URL_NOT_APPROVED
    public_message = "The URL is not an approved official source."


class ApprovalError(AppError):
    code = ErrorCode.APPROVAL_INVALID
    public_message = "The approval is not valid for this action."


class WindowError(AppError):
    code = ErrorCode.WINDOW_INVALID
    public_message = "The review period is invalid."


def safe_error_fields(exc: BaseException) -> dict[str, str]:
    """Loggable description of any exception without its message.

    Third-party exception messages may contain request content, so only the type name and (for
    :class:`AppError`) the code are exposed.
    """
    fields = {"error_type": type(exc).__name__}
    if isinstance(exc, AppError):
        fields["error_code"] = str(exc.code)
    return fields
