"""LLM provider foundation (Phase 3).

* :mod:`groww_capstone.llm.base` — provider protocol and normalised errors.
* :mod:`groww_capstone.llm.client` — guarded, budgeted structured-output client with bounded repair.
* :mod:`groww_capstone.llm.groq_provider` — Groq (intended real provider; **no live calls in
  Phase 3**).
* :mod:`groww_capstone.llm.fake` — deterministic offline provider for tests.
"""

from __future__ import annotations

from groww_capstone.config import LlmProvider as ProviderKind
from groww_capstone.config import Settings
from groww_capstone.llm.base import LlmProvider, LlmProviderError
from groww_capstone.llm.client import StructuredLlmClient


def client_from_settings(settings: Settings, provider: LlmProvider | None = None
                         ) -> StructuredLlmClient | None:
    """A client when an LLM may be used, else ``None`` (deterministic path).

    Returns ``None`` when ``RAG_USE_LLM`` is false or no Groq key is configured — the system then
    runs fully deterministically; it never pretends a model was called.
    """
    if provider is None:
        if not settings.rag_use_llm or settings.llm_provider is not ProviderKind.GROQ:
            return None
        if settings.groq_api_key is None:
            return None
        from groww_capstone.llm.groq_provider import GroqProvider

        provider = GroqProvider(api_key=settings.groq_api_key.get_secret_value(),
                                model=settings.llm_model)
    return StructuredLlmClient(
        provider, max_requests=settings.llm_max_requests_per_run,
        max_repair_retries=settings.llm_max_repair_retries,
        timeout_seconds=settings.llm_timeout_seconds,
        max_output_tokens=settings.llm_max_output_tokens,
    )


__all__ = ["LlmProvider", "LlmProviderError", "StructuredLlmClient", "client_from_settings"]
