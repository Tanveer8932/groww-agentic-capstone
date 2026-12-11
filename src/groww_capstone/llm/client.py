"""Guarded, budgeted structured-output client (Phase 3; telemetry corrected in Phase 8.1).

Adapted from ``groww-review-agent/src/groww_pulse/analysis/llm/client.py`` (validate against a
Pydantic model, semantic validator, bounded repair retry, budget check). Differences:

* every request passes :func:`guard_llm_request` **before** it reaches the provider;
* every response is privacy-scanned after parsing and rejected on any finding — model text cannot
  enter state or storage until it is validated;
* no response cache and no prompt/response logging or tracing (only counts are kept);
* a per-run request budget and a per-request timeout;
* repair retries are bounded by ``LLM_MAX_REPAIR_RETRIES`` and distinct from provider transport
  retries and from Agentic RAG retrieval retries.

Phase 8.1:

* the schema sent to the provider is the strict-mode compatible transform of the Pydantic schema
  (:func:`groww_capstone.llm.schema.provider_schema`); ``null`` for an originally optional key is
  removed before the **unchanged** local Pydantic + semantic + privacy validation;
* a caller may raise the per-call output-token budget (``max_output_tokens``) — reasoning tokens
  of gpt-oss models count toward it — never above :data:`MAX_OUTPUT_TOKENS_CAP`;
* usage separates requests attempted, responses received, accepted outputs, provider-side output
  failures (generation failed / truncated / empty), local validation failures, provider errors by
  safe kind, repair retries, and per-operation outcomes (``operations``). Provider-side output
  failures now count as rejected outputs and get the same bounded repair as local rejections.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from groww_capstone.errors import PrivacyViolationError
from groww_capstone.llm.base import (
    RESPONSE_RECEIVED_FAILURES,
    ChatMessage,
    LlmBudgetError,
    LlmOutputError,
    LlmProvider,
    LlmProviderError,
)
from groww_capstone.llm.schema import provider_schema, strip_null_optionals
from groww_capstone.logging import log_event
from groww_capstone.privacy.detector import default_service
from groww_capstone.privacy.guards import guard_llm_request

_log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

#: Upper bound for any per-call output-token budget (matches the LLM_MAX_OUTPUT_TOKENS bound).
MAX_OUTPUT_TOKENS_CAP = 4000


class OutputRejected(ValueError):
    """Raised by a semantic validator. The message must be a fixed code, never content."""


def _safe_code(code: str) -> str:
    return code if code.replace("_", "").isalnum() and len(code) <= 64 else "rejected"


@dataclass
class OperationUsage:
    """Per-operation (prompt_id) counts. ``calls`` = ``complete()`` invocations."""

    calls: int = 0
    accepted: int = 0
    requests: int = 0
    responses_received: int = 0
    provider_errors: int = 0
    provider_output_failures: int = 0
    local_validation_failures: int = 0
    repair_retries: int = 0
    budget_exhausted: int = 0
    error_codes: list[str] = field(default_factory=list)

    @property
    def failed_calls(self) -> int:
        """Calls that returned no accepted output (the caller used its deterministic path)."""
        return self.calls - self.accepted

    def as_dict(self) -> dict[str, object]:
        return {"calls": self.calls, "accepted": self.accepted, "failed_calls": self.failed_calls,
                "requests": self.requests, "responses_received": self.responses_received,
                "provider_errors": self.provider_errors,
                "provider_output_failures": self.provider_output_failures,
                "local_validation_failures": self.local_validation_failures,
                "repair_retries": self.repair_retries, "budget_exhausted": self.budget_exhausted,
                "error_codes": sorted(set(self.error_codes)),
                "error_code_counts": dict(sorted(Counter(self.error_codes).items()))}


@dataclass
class LlmUsage:
    requests: int = 0  # provider requests attempted (sent to provider.generate)
    repair_retries: int = 0
    provider_errors: int = 0  # requests that failed without a usable response (by kind below)
    rejected_outputs: int = 0  # provider_output_failures + local_validation_failures
    input_tokens: int = 0
    output_tokens: int = 0
    accepted_outputs: int = 0  # Phase 7: structured outputs that passed every validation
    error_codes: list[str] = field(default_factory=list)  # safe codes only, never content
    response_models: list[str] = field(default_factory=list)  # provider-reported model IDs
    # Phase 8.1
    responses_received: int = 0  # HTTP-200 responses (including truncated / empty ones)
    provider_output_failures: int = 0  # generation failed (HTTP 400), truncated, or empty
    local_validation_failures: int = 0  # JSON / Pydantic / semantic / privacy rejection
    budget_exhausted: int = 0
    operations: dict[str, OperationUsage] = field(default_factory=dict)

    def op(self, prompt_id: str) -> OperationUsage:
        return self.operations.setdefault(_safe_code(prompt_id.replace(".", "_")), OperationUsage())


@dataclass
class StructuredLlmClient:
    provider: LlmProvider
    max_requests: int = 6
    max_repair_retries: int = 1
    timeout_seconds: float = 30.0
    max_output_tokens: int = 800
    usage: LlmUsage = field(default_factory=LlmUsage)

    def complete(
        self, *, prompt_id: str, system: str, user: str, output_model: type[T],
        validator: Callable[[T], None] | None = None, max_output_tokens: int | None = None,
    ) -> T:
        op = self.usage.op(prompt_id)
        op.calls += 1
        messages: list[ChatMessage] = [{"role": "user", "content": user}]
        original_schema = output_model.model_json_schema()
        schema = provider_schema(original_schema)
        budget = min(MAX_OUTPUT_TOKENS_CAP, max(self.max_output_tokens, max_output_tokens or 0))
        last_code = "invalid_output"
        for attempt in range(self.max_repair_retries + 1):
            if self.usage.requests >= self.max_requests:
                self.usage.budget_exhausted += 1
                op.budget_exhausted += 1
                self._record(op, "budget_exhausted")
                raise LlmBudgetError()
            guard_llm_request({"system": system, "messages": messages})  # boundary 4
            self.usage.requests += 1
            op.requests += 1
            try:
                resp = self.provider.generate(system=system, messages=messages, schema=schema,
                                              max_tokens=budget,
                                              timeout_seconds=self.timeout_seconds)
            except LlmOutputError as exc:  # provider could not deliver a usable output
                last_code = str(exc.failure)
                if exc.failure in RESPONSE_RECEIVED_FAILURES:
                    self.usage.responses_received += 1
                    op.responses_received += 1
                self.usage.provider_output_failures += 1
                op.provider_output_failures += 1
                self.usage.rejected_outputs += 1
                self._record(op, last_code)
                self._note(prompt_id, last_code, attempt, exc.http_status)
            except LlmProviderError as exc:
                code = str(exc.failure)
                self.usage.provider_errors += 1
                op.provider_errors += 1
                self._record(op, code)
                self._note(prompt_id, code, attempt, exc.http_status)
                raise
            except Exception:  # noqa: BLE001 - unknown provider failure: normalise, never echo
                self.usage.provider_errors += 1
                op.provider_errors += 1
                self._record(op, "provider_exception")
                self._note(prompt_id, "provider_exception", attempt, None)
                raise LlmProviderError() from None
            else:
                self.usage.responses_received += 1
                op.responses_received += 1
                if resp.model and resp.model not in self.usage.response_models:
                    self.usage.response_models.append(resp.model)
                self.usage.input_tokens += resp.input_tokens
                self.usage.output_tokens += resp.output_tokens
                try:
                    data = json.loads(resp.text)
                    if default_service.scan_structure(data).has_findings:
                        raise PrivacyViolationError(details={"boundary": "llm_output"})
                    parsed = output_model.model_validate(
                        strip_null_optionals(data, original_schema))
                    if validator is not None:
                        validator(parsed)
                    log_event(_log, "llm.output_accepted", operation=prompt_id, attempt=attempt)
                    self.usage.accepted_outputs += 1
                    op.accepted += 1
                    return parsed
                except PrivacyViolationError:
                    last_code = "sensitive_output"
                except (ValueError, ValidationError) as exc:
                    last_code = str(exc) if isinstance(exc, OutputRejected) else "invalid_output"
                self.usage.rejected_outputs += 1
                self.usage.local_validation_failures += 1
                op.local_validation_failures += 1
                self._record(op, _safe_code(last_code))
                self._note(prompt_id, last_code, attempt, None)
            if attempt < self.max_repair_retries:
                self.usage.repair_retries += 1
                op.repair_retries += 1
                # The rejected output is NOT echoed back (it may be unsafe); only the code is.
                messages = [
                    {"role": "user", "content": user},
                    {"role": "user", "content": f"Your previous reply was rejected "
                     f"({_safe_code(last_code)}). Reply again with JSON that matches the schema "
                     "and the rules exactly."},
                ]
        raise LlmOutputError(details={"repair_retries": self.usage.repair_retries})

    def _record(self, op: OperationUsage, code: str) -> None:
        self.usage.error_codes.append(code)
        op.error_codes.append(code)

    @staticmethod
    def _note(prompt_id: str, code: str, attempt: int, http_status: int | None) -> None:
        log_event(_log, "llm.output_rejected", operation=prompt_id, reason=_safe_code(code),
                  attempt=attempt, http_status=http_status)
