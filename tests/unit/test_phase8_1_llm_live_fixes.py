"""Phase 8.1: regression tests for the live Groq root causes, verified OFFLINE (fake SDK client /
fake provider; nothing here is reported as live-model behaviour).

Root causes (live evidence in docs/live-integration-setup.md):

1. ``rag_plan`` / ``reviewer_second_opinion``: strict structured outputs require every property
   in ``required``; Pydantic fields with defaults were optional → HTTP 400
   ``invalid_request_error`` (``param=response_format``) → reported only as ``provider_error``.
2. ``weekly.theme_clustering.v1``: reasoning tokens count toward ``max_completion_tokens`` (800);
   the clustering output stopped with ``finish_reason=length`` → ``LlmOutputError`` that the client
   mislabelled ``schema_rejected_by_provider`` and never counted as a rejected output.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any

import groq
import httpx
import pytest
from fixtures.phase4 import llm_client
from fixtures.phase5 import UNIT_REVIEWS
from pydantic import BaseModel, ValidationError

from groww_capstone.compliance.reviewer import LlmReviewOpinion
from groww_capstone.feedback import themes as T
from groww_capstone.feedback.actions import LlmActions
from groww_capstone.investor.orchestrator import LlmTopicHint
from groww_capstone.jobs.live_llm_smoke import operation_summary, totals, usage_report
from groww_capstone.llm.base import (
    LlmBudgetError,
    LlmOutputError,
    LlmProviderError,
    ProviderFailure,
)
from groww_capstone.llm.client import MAX_OUTPUT_TOKENS_CAP, StructuredLlmClient
from groww_capstone.llm.fake import FakeProvider
from groww_capstone.llm.groq_provider import GroqProvider, classify_status_error
from groww_capstone.llm.schema import provider_schema, strict_schema_issues, strip_null_optionals
from groww_capstone.rag.drafting import LlmDraft
from groww_capstone.rag.planner import LlmQueryProposal

ALL_MODELS = [LlmQueryProposal, LlmReviewOpinion, T.LlmClustering, LlmActions, LlmDraft,
              LlmTopicHint]
SECRET_MSG = "raw provider message mentioning schema and a canary value 0xCANARY"


# ------------------------------------------------------------------ schema compatibility
def test_root_cause_planner_and_reviewer_schemas_were_not_strict_compatible() -> None:
    assert strict_schema_issues(LlmQueryProposal.model_json_schema()) == ["optional_property"]
    assert strict_schema_issues(LlmReviewOpinion.model_json_schema()) == ["optional_property"]
    # the operations that worked live were already compatible
    for m in (T.LlmClustering, LlmActions, LlmDraft, LlmTopicHint):
        assert strict_schema_issues(m.model_json_schema()) == []


@pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.__name__)
def test_provider_schema_is_strict_compatible_for_every_llm_operation(model: type) -> None:
    original = model.model_json_schema()
    transformed = provider_schema(original)
    assert strict_schema_issues(transformed) == []
    assert original == model.model_json_schema()  # input not mutated


def test_optional_fields_become_required_and_nullable_constraints_kept() -> None:
    sch = provider_schema(LlmQueryProposal.model_json_schema())
    assert sch["required"] == ["search_queries", "candidate_source_ids"]
    assert sch["properties"]["candidate_source_ids"]["anyOf"][1] == {"type": "null"}
    sq = sch["properties"]["search_queries"]  # required field untouched (constraints kept)
    assert sq["maxItems"] == 2 and sq["items"]["maxLength"] == 200
    op = provider_schema(LlmReviewOpinion.model_json_schema())["properties"]["concerns"]
    assert op["anyOf"][0]["maxItems"] == 5 and "enum" in op["anyOf"][0]["items"]


def test_defaults_dropped_and_property_named_default_kept() -> None:
    class M(BaseModel):
        default: str
        n: int = 3

    sch = provider_schema(M.model_json_schema())
    assert "default" in sch["properties"] and "default" not in sch["properties"]["n"]["anyOf"][0]
    assert strict_schema_issues(sch) == [] and "default_keyword" in strict_schema_issues(
        M.model_json_schema())


def test_null_optionals_stripped_but_local_validation_unchanged() -> None:
    orig = LlmReviewOpinion.model_json_schema()
    ok = LlmReviewOpinion.model_validate(strip_null_optionals(
        {"opinion": "agree", "concerns": None}, orig))
    assert ok.concerns == []
    with pytest.raises(ValidationError):  # required field null is NOT stripped → still rejected
        LlmReviewOpinion.model_validate(strip_null_optionals({"opinion": None}, orig))
    with pytest.raises(ValidationError):  # unknown enum still rejected
        LlmReviewOpinion.model_validate(strip_null_optionals(
            {"opinion": "agree", "concerns": ["buy_now"]}, orig))
    with pytest.raises(ValidationError):  # extra keys still rejected
        LlmReviewOpinion.model_validate(strip_null_optionals(
            {"opinion": "agree", "concerns": None, "x": 1}, orig))
    with pytest.raises(ValidationError):  # more than two queries still rejected
        LlmQueryProposal.model_validate(strip_null_optionals(
            {"search_queries": ["aa", "bb", "cc"], "candidate_source_ids": None},
            LlmQueryProposal.model_json_schema()))


def test_client_sends_strict_schema_and_accepts_null_optional() -> None:
    fake = FakeProvider([json.dumps({"search_queries": ["exit load"],
                                     "candidate_source_ids": None})])
    out = llm_client(fake).complete(prompt_id="rag_plan", system="s", user="u",
                                    output_model=LlmQueryProposal)
    assert out.candidate_source_ids == []
    assert strict_schema_issues(fake.requests[0].schema) == []


# ------------------------------------------------------------------ Groq error classification
class _Sdk:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.calls: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw: Any) -> Any:
        self.calls.append(kw)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


_REQ = httpx.Request("POST", "https://api.groq.invalid/openai/v1/chat/completions")


def _status_error(cls: type, status: int, **err: Any) -> Exception:
    body = {"error": {"message": SECRET_MSG, "type": "invalid_request_error", **err}}
    return cls(SECRET_MSG, response=httpx.Response(status, request=_REQ), body=body)


def _resp(content: str | None, finish: str = "stop") -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason=finish, message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=20),
        model="openai/gpt-oss-120b")


def _gen(outcome: Any, schema: dict[str, Any] | None = None) -> tuple[Any, _Sdk]:
    sdk = _Sdk(outcome)
    prov = GroqProvider(api_key="", model="openai/gpt-oss-120b", client=sdk)
    sch = schema or provider_schema(LlmReviewOpinion.model_json_schema())
    return (lambda: prov.generate(system="s", messages=[{"role": "user", "content": "u"}],
                                  schema=sch, max_tokens=800, timeout_seconds=5)), sdk


@pytest.mark.parametrize(("exc", "kind", "status", "err_cls"), [
    (_status_error(groq.BadRequestError, 400, param="response_format"),
     ProviderFailure.INVALID_REQUEST_SCHEMA, 400, LlmProviderError),
    (_status_error(groq.BadRequestError, 400, code="json_validate_failed"),
     ProviderFailure.GENERATION_FAILED, 400, LlmOutputError),
    (groq.BadRequestError("x", response=httpx.Response(400, request=_REQ), body={"error": {
        "message": "property 'foo' is unsupported", "param": "foo"}}),
     ProviderFailure.UNSUPPORTED_PARAMETER, 400, LlmProviderError),
    (groq.BadRequestError("x", response=httpx.Response(400, request=_REQ), body=None),
     ProviderFailure.INVALID_REQUEST, 400, LlmProviderError),
    (_status_error(groq.AuthenticationError, 401), ProviderFailure.AUTHENTICATION, 401,
     LlmProviderError),
    (_status_error(groq.PermissionDeniedError, 403), ProviderFailure.PERMISSION, 403,
     LlmProviderError),
    (_status_error(groq.NotFoundError, 404), ProviderFailure.MODEL_NOT_FOUND, 404,
     LlmProviderError),
    (_status_error(groq.RateLimitError, 429), ProviderFailure.RATE_LIMITED, 429,
     LlmProviderError),
    (_status_error(groq.InternalServerError, 503), ProviderFailure.SERVER_ERROR, 503,
     LlmProviderError),
    (groq.APITimeoutError(request=_REQ), ProviderFailure.TIMEOUT, None, LlmProviderError),
    (groq.APIConnectionError(request=_REQ), ProviderFailure.CONNECTION, None, LlmProviderError),
])
def test_groq_errors_are_classified_safely(exc: Exception, kind: ProviderFailure,
                                           status: int | None, err_cls: type,
                                           caplog: pytest.LogCaptureFixture) -> None:
    call, _ = _gen(exc)
    with caplog.at_level(logging.DEBUG), pytest.raises(err_cls) as info:
        call()
    err = info.value
    assert err.failure is kind and err.http_status == status
    assert "CANARY" not in str(err) and "CANARY" not in repr(err.details)
    assert err.__cause__ is None and err.__suppress_context__  # SDK exception not chained
    assert "CANARY" not in caplog.text


def test_classifier_is_pure_and_message_never_returned() -> None:
    assert classify_status_error(400, "", "response_format", "") is \
        ProviderFailure.INVALID_REQUEST_SCHEMA
    assert classify_status_error(400, "", "", "json_schema: 'required' must list every key") is \
        ProviderFailure.INVALID_REQUEST_SCHEMA
    assert classify_status_error(418, "", "", "") is ProviderFailure.OTHER


def test_truncated_and_empty_outputs_are_classified() -> None:
    call, _ = _gen(_resp('{"opinion": "agree"}', finish="length"))
    with pytest.raises(LlmOutputError) as info:
        call()
    assert info.value.failure is ProviderFailure.OUTPUT_TRUNCATED
    call, _ = _gen(_resp(""))
    with pytest.raises(LlmOutputError) as info:
        call()
    assert info.value.failure is ProviderFailure.EMPTY_OUTPUT


def test_strict_preflight_refuses_incompatible_schema_without_a_request() -> None:
    call, sdk = _gen(_resp("{}"), schema=LlmQueryProposal.model_json_schema())
    with pytest.raises(LlmProviderError) as info:
        call()
    assert info.value.failure is ProviderFailure.INVALID_REQUEST_SCHEMA and sdk.calls == []


def test_successful_groq_request_parameters() -> None:
    call, sdk = _gen(_resp('{"opinion": "agree", "concerns": null}'))
    resp = call()
    kw = sdk.calls[0]
    assert resp.model == "openai/gpt-oss-120b"
    assert kw["response_format"]["json_schema"]["strict"] is True
    assert kw["include_reasoning"] is False and kw["reasoning_effort"] == "low"
    assert kw["max_completion_tokens"] == 800 and kw["stream"] is False


# ------------------------------------------------------------------ telemetry
def _truncated() -> LlmOutputError:
    return LlmOutputError(details={"failure": ProviderFailure.OUTPUT_TRUNCATED,
                                   "http_status": 200})


def test_provider_output_failure_is_counted_rejected_and_repaired() -> None:
    fake = FakeProvider([_truncated(), json.dumps({"opinion": "agree", "concerns": None})])
    client = StructuredLlmClient(fake, max_repair_retries=1)
    client.complete(prompt_id="reviewer_second_opinion", system="s", user="u",
                    output_model=LlmReviewOpinion)
    u = client.usage
    assert (u.requests, u.responses_received, u.accepted_outputs) == (2, 2, 1)
    assert (u.provider_output_failures, u.local_validation_failures, u.rejected_outputs) == (1, 0, 1)
    assert u.repair_retries == 1 and u.error_codes == ["output_truncated"]
    assert "output_truncated" in fake.requests[1].messages[-1]["content"]  # repair note: code only
    op = u.operations["reviewer_second_opinion"]
    assert (op.calls, op.accepted, op.failed_calls) == (1, 1, 0)


def test_generation_failure_twice_is_bounded_and_reported() -> None:
    gen = LlmOutputError(details={"failure": ProviderFailure.GENERATION_FAILED,
                                  "http_status": 400})
    fake = FakeProvider([gen, gen, gen])
    client = StructuredLlmClient(fake, max_repair_retries=1)
    with pytest.raises(LlmOutputError):
        client.complete(prompt_id="weekly.theme_clustering.v1", system="s", user="u",
                        output_model=LlmReviewOpinion)
    assert len(fake.requests) == 2  # 1 attempt + 1 repair, never more
    r = usage_report(client, "m")
    assert r["requests"] == 2 and r["responses_received"] == 0
    assert r["structured_outputs_rejected"] == 2 and r["provider_output_failures"] == 2
    assert r["error_code_counts"] == {"structured_output_generation_failed": 2}
    assert r["operations"]["weekly_theme_clustering_v1"]["failed_calls"] == 1


def test_rate_limit_is_not_retried_by_the_client() -> None:
    rl = LlmProviderError(details={"failure": ProviderFailure.RATE_LIMITED, "http_status": 429})
    fake = FakeProvider([rl, json.dumps({"opinion": "agree", "concerns": None})])
    client = StructuredLlmClient(fake, max_repair_retries=1)
    with pytest.raises(LlmProviderError):
        client.complete(prompt_id="rag_plan", system="s", user="u", output_model=LlmReviewOpinion)
    assert len(fake.requests) == 1
    r = usage_report(client, "m")
    assert r["provider_errors"] == 1 and r["error_codes"] == ["rate_limited"]
    assert r["responses_received"] == 0 and r["structured_outputs_accepted"] == 0


def test_budget_exhaustion_is_counted() -> None:
    client = StructuredLlmClient(FakeProvider([]), max_requests=0)
    with pytest.raises(LlmBudgetError):
        client.complete(prompt_id="rag_draft", system="s", user="u", output_model=LlmTopicHint)
    assert client.usage.budget_exhausted == 1 and client.usage.requests == 0
    assert client.usage.operations["rag_draft"].failed_calls == 1


def test_usage_reconciles_and_operation_summary_status() -> None:
    ok = json.dumps({"topic": "nav"})
    a = StructuredLlmClient(FakeProvider([ok, "not json", ok]), max_repair_retries=1)
    a.complete(prompt_id="orchestrator_topic", system="s", user="u", output_model=LlmTopicHint)
    a.complete(prompt_id="rag_plan", system="s", user="u", output_model=LlmTopicHint)
    b = StructuredLlmClient(FakeProvider([LlmProviderError()]))
    with pytest.raises(LlmProviderError):
        b.complete(prompt_id="rag_plan", system="s", user="u", output_model=LlmTopicHint)
    usages = [usage_report(a, "m"), usage_report(b, "m")]
    t = totals(usages)
    assert t["requests"] == 4 and t["structured_outputs_accepted"] == 2
    # every request either received a response or failed at the provider
    assert t["requests"] == t["responses_received"] + t["provider_errors"]
    assert t["responses_received"] == (t["structured_outputs_accepted"]
                                       + t["local_validation_failures"])
    s = operation_summary(usages)
    assert s["orchestrator_topic"]["status"] == "live_ok"
    assert s["rag_plan"]["status"] == "partial" and s["rag_plan"]["calls"] == 2
    assert s["rag_plan"]["error_code_counts"] == {"invalid_output": 1, "provider_error": 1}


def test_operation_summary_counts_repeated_codes() -> None:
    """Found in the live retest: per-operation code counts were de-duplicated per client."""
    c = StructuredLlmClient(FakeProvider(["not json", "not json"]), max_repair_retries=1)
    with pytest.raises(LlmOutputError):
        c.complete(prompt_id="rag_draft", system="s", user="u", output_model=LlmTopicHint)
    s = operation_summary([usage_report(c, "m")])
    assert s["rag_draft"]["error_code_counts"] == {"invalid_output": 2}
    assert s["rag_draft"]["local_validation_failures"] == 2 and s["rag_draft"]["status"] == "failed"


def test_fallback_is_never_counted_as_live_output() -> None:
    s = operation_summary([usage_report(StructuredLlmClient(FakeProvider([LlmProviderError()])),
                                        "m")])
    assert s == {}  # no calls → nothing reported as live
    c = StructuredLlmClient(FakeProvider([_truncated(), _truncated()]), max_repair_retries=1)
    res = T.cluster_reviews("run_abcdefghij", UNIT_REVIEWS, c)
    assert res.method == T.METHOD_DETERMINISTIC and res.fallback_reason == "llm_output_invalid"
    s = operation_summary([usage_report(c, "m")])
    assert s["weekly_theme_clustering_v1"]["status"] == "failed"
    assert s["weekly_theme_clustering_v1"]["accepted"] == 0


# ------------------------------------------------------------------ clustering output budget
def test_clustering_requests_a_budget_scaled_to_the_review_count() -> None:
    fake = FakeProvider([LlmProviderError()])
    T.cluster_reviews("run_abcdefghij", UNIT_REVIEWS, llm_client(fake))
    expected = T.clustering_output_budget(len(UNIT_REVIEWS))
    assert fake.requests[0].max_tokens == expected > 800


def test_per_call_budget_is_capped_and_never_below_the_default() -> None:
    fake = FakeProvider([json.dumps({"topic": "nav"})] * 2)
    c = StructuredLlmClient(fake, max_output_tokens=800)
    c.complete(prompt_id="t", system="s", user="u", output_model=LlmTopicHint,
               max_output_tokens=10**6)
    c.complete(prompt_id="t", system="s", user="u", output_model=LlmTopicHint,
               max_output_tokens=100)
    assert [r.max_tokens for r in fake.requests] == [MAX_OUTPUT_TOKENS_CAP, 800]
