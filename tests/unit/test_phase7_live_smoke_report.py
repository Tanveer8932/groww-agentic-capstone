"""Phase 7: the live-LLM smoke report distinguishes provider calls, accepted structured outputs,
safe error codes and deterministic fallback — verified OFFLINE with the fake provider (never
reported as live-model behaviour)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from groww_capstone.jobs.live_llm_smoke import readiness, usage_report, run
from groww_capstone.llm.base import LlmProviderError
from groww_capstone.llm.client import StructuredLlmClient
from groww_capstone.llm.fake import FakeProvider


class _Out(BaseModel):
    label: str


def test_usage_report_counts_accepted_and_rejected_outputs() -> None:
    client = StructuredLlmClient(FakeProvider(script=["not json", '{"label": "ok"}']),
                                 max_repair_retries=1)
    client.complete(prompt_id="t", system="s", user="u", output_model=_Out)
    r = usage_report(client, "configured-model")
    assert r["provider_called"] and r["requests"] == 2
    assert (r["structured_outputs_accepted"], r["structured_outputs_rejected"]) == (1, 1)
    assert r["error_codes"] == ["invalid_output"] and r["configured_model"] == "configured-model"


def test_usage_report_provider_error_and_no_client() -> None:
    client = StructuredLlmClient(FakeProvider(script=[LlmProviderError()]))
    try:
        client.complete(prompt_id="t", system="s", user="u", output_model=_Out)
    except LlmProviderError:
        pass
    r = usage_report(client, "m")
    assert r["provider_errors"] == 1 and r["error_codes"] == ["provider_error"]
    assert r["structured_outputs_accepted"] == 0
    none = usage_report(None, "m")
    assert none["provider_called"] is False and none["requests"] == 0


def test_smoke_never_runs_without_configuration(clean_env: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert readiness()["live_validation"] == "pending"
    assert run(["--confirm-live"]) == 0
    out = capsys.readouterr().out
    assert '"executed": false' in out and "GROQ_API_KEY is not set" in out
