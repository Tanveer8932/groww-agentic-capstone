"""Deterministic fake provider for offline tests and smoke runs.

It returns scripted responses in order (or raises scripted errors). Results produced with it are
**never** reported as live-model behaviour. It records the requests it receives *after* the client
has applied ``guard_llm_request`` so tests can assert that nothing sensitive reached a provider.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from groww_capstone.llm.base import ChatMessage, LlmProviderError, ProviderResponse

Script = str | Exception | Callable[[str, list[ChatMessage]], str]


@dataclass
class CapturedRequest:
    system: str
    messages: list[ChatMessage]
    schema: dict[str, Any]
    max_tokens: int = 0  # Phase 8.1: per-call output-token budget actually requested


@dataclass
class FakeProvider:
    script: Sequence[Script] = ()
    model_name: str = "fake-deterministic"
    requests: list[CapturedRequest] = field(default_factory=list)
    responses: list[str] = field(default_factory=list)
    _cursor: int = 0

    @property
    def name(self) -> str:
        return "fake"

    @property
    def model(self) -> str:
        return self.model_name

    def generate(self, *, system: str, messages: list[ChatMessage], schema: dict[str, Any],
                 max_tokens: int, timeout_seconds: float) -> ProviderResponse:
        self.requests.append(CapturedRequest(system, [dict(m) for m in messages], schema, max_tokens))  # type: ignore[misc]
        if self._cursor >= len(self.script):
            raise LlmProviderError("The fake provider has no scripted response left.")
        item = self.script[self._cursor]
        self._cursor += 1
        if isinstance(item, Exception):
            raise item
        text = item(system, messages) if callable(item) else item
        self.responses.append(text)
        return ProviderResponse(text, input_tokens=len(system) // 4, output_tokens=len(text) // 4)
