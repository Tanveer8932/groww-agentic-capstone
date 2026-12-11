"""Provider contract for structured-output LLM calls (Phase 3).

Adapted from ``groww-review-agent/src/groww_pulse/analysis/llm/base.py`` (provider protocol with a
JSON-schema structured-output call). Providers never log prompts or responses, and their errors are
normalised into :class:`LlmProviderError` / :class:`LlmOutputError` with safe messages.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Protocol, TypedDict

from groww_capstone.errors import AppError, ErrorCode


class ChatMessage(TypedDict):
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class ProviderResponse:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    model: str | None = None  # model identifier reported by the provider (Phase 7 smoke report)

    def __repr__(self) -> str:  # never echo model output
        return f"ProviderResponse(chars={len(self.text)})"


class LlmProvider(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def model(self) -> str: ...

    def generate(self, *, system: str, messages: list[ChatMessage], schema: dict[str, Any],
                 max_tokens: int, timeout_seconds: float) -> ProviderResponse: ...


class ProviderFailure(StrEnum):
    """Safe, allowlisted classification of a provider failure (Phase 8.1).

    Derived from the SDK exception class, the HTTP status and allowlisted provider error codes.
    Never derived from (or carrying) prompts, model output, or provider message text.
    """

    AUTHENTICATION = "authentication_error"
    PERMISSION = "permission_denied"
    RATE_LIMITED = "rate_limited"
    CONNECTION = "connection_error"
    TIMEOUT = "timeout"
    MODEL_NOT_FOUND = "model_not_found"
    UNSUPPORTED_PARAMETER = "unsupported_parameter"
    INVALID_REQUEST_SCHEMA = "invalid_request_schema"
    INVALID_REQUEST = "invalid_request"
    SERVER_ERROR = "server_error"
    # The provider accepted the request but could not deliver a usable structured output.
    GENERATION_FAILED = "structured_output_generation_failed"
    OUTPUT_TRUNCATED = "output_truncated"
    EMPTY_OUTPUT = "empty_output"
    OTHER = "provider_error"


#: Provider-output failures where an HTTP 200 response was received (vs. an HTTP error).
RESPONSE_RECEIVED_FAILURES = frozenset({ProviderFailure.OUTPUT_TRUNCATED,
                                        ProviderFailure.EMPTY_OUTPUT})


def _failure_of(details: dict[str, object], default: ProviderFailure) -> ProviderFailure:
    value = details.get("failure")
    try:
        return ProviderFailure(value) if isinstance(value, str) else default
    except ValueError:
        return default


class LlmProviderError(AppError):
    """The provider could not produce a response (network, auth, rate limit, timeout, bad
    request). ``failure`` and ``http_status`` are safe classifications (Phase 8.1)."""

    code = ErrorCode.VALIDATION_FAILED
    public_message = "The language model provider is unavailable."

    @property
    def failure(self) -> ProviderFailure:
        return _failure_of(self.details, ProviderFailure.OTHER)

    @property
    def http_status(self) -> int | None:
        value = self.details.get("http_status")
        return value if isinstance(value, int) else None


class LlmOutputError(AppError):
    """The provider responded, but the output was invalid after the allowed repair attempts.

    Raised by a provider when it could not deliver a usable structured output (generation
    failure, truncation, empty output), and by the client after local validation failed."""

    code = ErrorCode.VALIDATION_FAILED
    public_message = "The language model output was invalid."

    @property
    def failure(self) -> ProviderFailure:
        return _failure_of(self.details, ProviderFailure.GENERATION_FAILED)

    @property
    def http_status(self) -> int | None:
        value = self.details.get("http_status")
        return value if isinstance(value, int) else None


class LlmBudgetError(AppError):
    code = ErrorCode.VALIDATION_FAILED
    public_message = "The language model request budget for this run is exhausted."
