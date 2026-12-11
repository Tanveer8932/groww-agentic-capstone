"""Groq provider (structured output).

Adapted from ``groww-review-agent/src/groww_pulse/analysis/llm/groq_provider.py``: JSON-schema
``response_format`` (strict for models that support it), reasoning text never requested, SDK
retries for transient errors only, and errors normalised without prompts or response bodies.
The ``groq`` SDK is imported lazily so the offline test suite never needs it or a key.

Phase 8.1: failures are classified into :class:`~groww_capstone.llm.base.ProviderFailure`
(safe enum + HTTP status) from the SDK exception class, the HTTP status, and allowlisted
provider fields. The provider's message text is inspected locally for a few fixed keywords to
tell a schema problem from an unsupported parameter; it is never stored, logged, or re-raised.
For strict-mode models the schema is checked locally first (:func:`strict_schema_issues`), so an
incompatible schema fails without spending a request.
"""

from __future__ import annotations

from typing import Any

from groww_capstone.llm.base import (
    ChatMessage,
    LlmOutputError,
    LlmProviderError,
    ProviderFailure,
    ProviderResponse,
)
from groww_capstone.llm.schema import strict_schema_issues

STRICT_SCHEMA_MODELS = frozenset({"openai/gpt-oss-20b", "openai/gpt-oss-120b"})
REASONING_MODELS = frozenset({"openai/gpt-oss-20b", "openai/gpt-oss-120b"})
#: Transient provider retries (SDK level: connection errors, 408/409/429/5xx) — distinct from
#: structured-output repair retries and from Agentic RAG retrieval retries.
TRANSPORT_MAX_RETRIES = 2
#: Provider error codes recognised verbatim (anything else is reported only by class/status).
_GENERATION_FAILED_CODES = frozenset({"json_validate_failed"})


def _error_fields(exc: Any) -> tuple[str, str, str]:
    """(code, param, lowercase message) from an SDK error body — for LOCAL classification only."""
    body = getattr(exc, "body", None)
    err = body.get("error", body) if isinstance(body, dict) else None
    if not isinstance(err, dict):
        return "", "", ""
    code, param, msg = err.get("code"), err.get("param"), err.get("message")
    return (code if isinstance(code, str) else "", param if isinstance(param, str) else "",
            msg.lower() if isinstance(msg, str) else "")


def classify_status_error(status: int | None, code: str, param: str, message: str
                          ) -> ProviderFailure:
    """Map an HTTP error response to a safe failure kind (pure; unit-tested offline)."""
    if code in _GENERATION_FAILED_CODES:
        return ProviderFailure.GENERATION_FAILED
    if status == 401:
        return ProviderFailure.AUTHENTICATION
    if status == 403:
        return ProviderFailure.PERMISSION
    if status == 404:
        return ProviderFailure.MODEL_NOT_FOUND
    if status == 429:
        return ProviderFailure.RATE_LIMITED
    if status == 408:
        return ProviderFailure.TIMEOUT
    if status is not None and status >= 500:
        return ProviderFailure.SERVER_ERROR
    if status in (400, 413, 422):
        if any(k in message for k in ("not supported", "unsupported", "unknown parameter",
                                      "unrecognized", "is not a valid parameter")) \
                and "schema" not in message:
            return ProviderFailure.UNSUPPORTED_PARAMETER
        if param == "response_format" or "json_schema" in message or "schema" in message:
            return ProviderFailure.INVALID_REQUEST_SCHEMA
        return ProviderFailure.INVALID_REQUEST
    return ProviderFailure.OTHER


class GroqProvider:
    def __init__(self, *, api_key: str, model: str, client: Any | None = None) -> None:
        if not api_key and client is None:
            raise LlmProviderError("GROQ_API_KEY is not configured.")
        self._model = model
        self._api_key = api_key
        self._client = client

    @property
    def name(self) -> str:
        return "groq"

    @property
    def model(self) -> str:
        return self._model

    @property
    def strict(self) -> bool:
        return self._model in STRICT_SCHEMA_MODELS

    def _sdk(self) -> Any:
        if self._client is None:
            import groq  # lazy

            self._client = groq.Groq(api_key=self._api_key, max_retries=TRANSPORT_MAX_RETRIES)
        return self._client

    def generate(self, *, system: str, messages: list[ChatMessage], schema: dict[str, Any],
                 max_tokens: int, timeout_seconds: float) -> ProviderResponse:
        import groq  # lazy; only reached when a real key is configured

        if self.strict and strict_schema_issues(schema):
            # Would be rejected with HTTP 400 (invalid_request_error, param=response_format).
            raise LlmProviderError(details={"failure": ProviderFailure.INVALID_REQUEST_SCHEMA,
                                            "local_preflight": True})
        chat = [{"role": "system", "content": system}] + [dict(m) for m in messages]
        extra: dict[str, Any] = {}
        if self._model in REASONING_MODELS:
            extra = {"reasoning_effort": "low", "include_reasoning": False}
        try:
            resp = self._sdk().chat.completions.create(
                model=self._model, messages=chat, max_completion_tokens=max_tokens,
                timeout=timeout_seconds, stream=False,
                response_format={"type": "json_schema", "json_schema": {
                    "name": "response", "strict": self.strict, "schema": schema}},
                **extra,
            )
        except groq.APIStatusError as exc:
            status = getattr(exc, "status_code", None)
            status = status if isinstance(status, int) else None
            kind = classify_status_error(status, *_error_fields(exc))
            details = {"failure": kind, "http_status": status}
            if kind is ProviderFailure.GENERATION_FAILED:
                raise LlmOutputError(details=details) from None
            raise LlmProviderError(details=details) from None
        except groq.APITimeoutError:  # subclass of APIConnectionError: check first
            raise LlmProviderError(details={"failure": ProviderFailure.TIMEOUT}) from None
        except groq.APIConnectionError:
            raise LlmProviderError(details={"failure": ProviderFailure.CONNECTION}) from None
        except groq.APIError:
            raise LlmProviderError(details={"failure": ProviderFailure.OTHER}) from None
        choice = resp.choices[0]
        if choice.finish_reason == "length":
            # Reasoning tokens count toward max_completion_tokens for gpt-oss models.
            raise LlmOutputError("The language model output was truncated.",
                                 details={"failure": ProviderFailure.OUTPUT_TRUNCATED,
                                          "http_status": 200})
        if not choice.message.content:
            raise LlmOutputError("The language model output was empty.",
                                 details={"failure": ProviderFailure.EMPTY_OUTPUT,
                                          "http_status": 200})
        usage = getattr(resp, "usage", None)
        return ProviderResponse(
            choice.message.content,
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            model=str(getattr(resp, "model", "") or "")[:100] or None,
        )
