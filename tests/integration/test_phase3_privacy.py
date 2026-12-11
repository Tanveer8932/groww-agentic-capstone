"""Phase 3 privacy hardening: adversarial detector cases and canary scans through the real Phase 3
graph (fake providers only). Canary values are SYNTHETIC and are never printed."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest

from fixtures.phase3_corpus import build_synthetic_corpus
from fixtures.synthetic import (
    CANARIES,
    SYNTH_AADHAAR,
    SYNTH_EMAIL,
    SYNTH_OTP,
    SYNTH_PAN,
    SYNTH_PHONE,
)
from groww_capstone.errors import PrivacyViolationError
from groww_capstone.feedback.ingestion import external_id_is_safe
from groww_capstone.llm.client import StructuredLlmClient
from groww_capstone.llm.fake import FakeProvider
from groww_capstone.logging import configure_logging
from groww_capstone.privacy.detector import PiiCategory, default_service
from groww_capstone.privacy.guards import guard_agent_state, guard_investor_question
from groww_capstone.rag.graph import RagContext, build_graph, recursion_limit, run_agentic_rag
from groww_capstone.storage.repositories import Storage

DIGIT_WORDS = "zero one two three four five six seven eight nine".split()


def words(digits: str) -> str:
    return " ".join(DIGIT_WORDS[int(d)] for d in digits)


def devanagari(digits: str) -> str:
    return "".join(chr(0x0966 + int(d)) for d in digits)


def found(text: str) -> set[PiiCategory]:
    return set(default_service.detect(text).categories)


# ------------------------------------------------------------------ adversarial detector cases
def test_repeated_otp_values_are_all_caught() -> None:
    text = f"OTP {SYNTH_OTP} {SYNTH_OTP}, again {SYNTH_OTP}"
    report = default_service.detect(text)
    assert set(report.categories) == {PiiCategory.OTP}  # adjacent repeats form one span
    assert SYNTH_OTP not in default_service.redact(text).text
    later = f"my otp is {SYNTH_OTP}. Earlier I typed {SYNTH_OTP} by mistake in the app."
    assert SYNTH_OTP not in default_service.redact(later).text


@pytest.mark.parametrize("text", [
    f"{SYNTH_OTP} - use this as the one time password",
    f"{SYNTH_OTP} was the OTP I got",
    f"the code {SYNTH_OTP} is my verification code",
])
def test_otp_with_reordered_context(text: str) -> None:
    assert PiiCategory.OTP in found(text)


@pytest.mark.parametrize("text", [SYNTH_OTP, f" {SYNTH_OTP}. ", f"here it is {SYNTH_OTP}",
                                  "4821 93", f"ok {SYNTH_OTP} thanks"])
def test_unlabelled_standalone_codes_fail_closed(text: str) -> None:
    assert default_service.detect(text).has_findings
    with pytest.raises(PrivacyViolationError):
        guard_investor_question(text)


@pytest.mark.parametrize("text", [
    "What is the minimum SIP of ₹ 1000 for HDFC Mid Cap Fund?", "₹ 5000", "2026",
    "Order 482193 was delayed", "SEBI circular no. SEBI / IMD / CIR No. 4 / 168230 / 09 dated "
    "June 30, 2009 abolished entry load for all mutual fund schemes.",
    "Last updated from sources: 2026-12-06", "An exit load of 1.00% applies within 1 year.",
])
def test_ordinary_financial_text_is_not_flagged(text: str) -> None:
    assert not default_service.detect(text).has_findings


@pytest.mark.parametrize("text,category", [
    (f"my otp is {words(SYNTH_OTP)}", PiiCategory.OTP),
    (f"aadhaar number {words(SYNTH_AADHAAR)}", PiiCategory.AADHAAR),
    (f"call me on {words(SYNTH_PHONE)}", PiiCategory.PHONE),
    (f"my account is {words('50200077713')}", PiiCategory.BANK_ACCOUNT),
    (f"here {words('91234056')}", PiiCategory.AMBIGUOUS_NUMBER),
])
def test_spelled_out_identifiers_in_sensitive_context(text: str, category) -> None:
    assert category in found(text)


def test_spelled_numbers_in_ordinary_prose_are_not_flagged() -> None:
    assert not found("I have two funds and one SIP for three years")


@pytest.mark.parametrize("text,category", [
    (devanagari(SYNTH_PHONE[:5]) + SYNTH_PHONE[5:], PiiCategory.PHONE),
    (f"otp {devanagari(SYNTH_OTP[:3])}{SYNTH_OTP[3:]}", PiiCategory.OTP),
    ("".join(chr(0xFF10 + int(d)) for d in SYNTH_PHONE), PiiCategory.PHONE),  # full-width
])
def test_mixed_unicode_digits(text: str, category) -> None:
    assert category in found(text)


@pytest.mark.parametrize("text,category", [
    (" ".join(SYNTH_PAN), PiiCategory.PAN),
    (f"{SYNTH_PAN[:5]}.{SYNTH_PAN[5:9]}.{SYNTH_PAN[9]}", PiiCategory.PAN),
    (f"{SYNTH_PAN[:5]}_{SYNTH_PAN[5:9]}_{SYNTH_PAN[9]}", PiiCategory.PAN),
    (f"pan {SYNTH_PAN.lower()[:5]}/{SYNTH_PAN[5:9]}/{SYNTH_PAN.lower()[9]}", PiiCategory.PAN),
    (f"{SYNTH_AADHAAR[:4]}.{SYNTH_AADHAAR[4:8]}.{SYNTH_AADHAAR[8:]}", PiiCategory.AADHAAR),
    (f"{SYNTH_AADHAAR[:4]}_{SYNTH_AADHAAR[4:8]}_{SYNTH_AADHAAR[8:]}", PiiCategory.AADHAAR),
    (" ".join(SYNTH_AADHAAR), PiiCategory.AADHAAR),
])
def test_separated_pan_and_aadhaar(text: str, category) -> None:
    assert category in found(text)


def test_lowercase_prose_is_not_mistaken_for_pan() -> None:
    assert not found("I invest about 2000 a month in SIPs")


def test_sensitive_values_in_nested_retrieval_plans_are_rejected() -> None:
    plan = {"plan": {"search_queries": ["exit load", {"nested": [f"pan {SYNTH_PAN}"]}]}}
    with pytest.raises(PrivacyViolationError) as exc:
        guard_agent_state(plan)
    assert SYNTH_PAN not in str(exc.value) and SYNTH_PAN not in repr(exc.value.details)


def test_uuid_shaped_review_ids_are_not_exempt() -> None:
    assert external_id_is_safe("8f1c2a3b-1234-4567-8912-3a5b7c9d0e1f")
    disguised = f"8f1c2a3b-1d2e-4f3a-8b9c-00{SYNTH_PHONE}"
    assert not external_id_is_safe(disguised)
    assert not external_id_is_safe(SYNTH_EMAIL.replace("@", "-at-") + f"-{SYNTH_PHONE}")


# ------------------------------------------------------------------ canaries through the graph
@pytest.fixture
def corpus(tmp_path: Path, storage: Storage):
    return build_synthetic_corpus(tmp_path, storage)


def _scan_text(blob: str) -> list[str]:
    return [name for name, value in CANARIES.items() if value in blob]


def test_canaries_never_survive_the_phase3_graph(corpus, tmp_path: Path) -> None:
    log_stream = io.StringIO()
    configure_logging("DEBUG", stream=log_stream)
    leak_json = json.dumps({"search_queries": [f"call {SYNTH_PHONE}"], "candidate_source_ids": []})
    fake = FakeProvider([leak_json, leak_json, leak_json, leak_json])
    ctx = RagContext(registry=corpus.registry, index=corpus.index, retriever=corpus.retriever,
                     min_score=0.0, llm=StructuredLlmClient(fake, max_repair_retries=1))
    questions = [
        f"My PAN is {SYNTH_PAN} and phone {SYNTH_PHONE}; what is the exit load of Synthetic "
        "Alpha Fund?",
        f"Email {SYNTH_EMAIL}. What is the minimum SIP of Synthetic Beta Fund?",
        "What is the exit load of Synthetic Alpha Fund?",
    ]
    outputs, errors, states = [], [], []
    for q in questions:
        try:
            sanitized = guard_investor_question(q)
        except PrivacyViolationError as exc:
            errors.append(f"{exc} {exc.details}")
            continue
        run = run_agentic_rag(sanitized, ctx)
        outputs.append(run.model_dump_json())
        graph = build_graph(ctx)
        states.append(json.dumps(graph.invoke(
            {"question": sanitized.value, "trace": []},
            config={"recursion_limit": recursion_limit(ctx.max_retries)}), default=str))
    assert outputs, "at least one question must have run through the graph"

    captured_requests = json.dumps([r.__dict__ for r in fake.requests], default=str)
    artefacts = [*outputs, *errors, *states, captured_requests, log_stream.getvalue()]
    for path in list(tmp_path.rglob("*")):
        if path.is_file():
            artefacts.append(path.read_bytes().decode("utf-8", errors="ignore"))
    leaks = sorted({name for blob in artefacts for name in _scan_text(blob)})
    assert leaks == [], f"canary categories leaked: {leaks}"  # names only, never values
    # The fake provider's PII-bearing output was rejected, never accepted into state.
    assert ctx.llm.usage.rejected_outputs >= 1
    assert all(SYNTH_PHONE not in r for r in outputs)
    configure_logging("INFO")


def test_injection_in_retrieved_content_cannot_steer_the_answer(corpus) -> None:
    ctx = RagContext(registry=corpus.registry, index=corpus.index, retriever=corpus.retriever,
                     min_score=0.0)
    for c in corpus.index.chunks:
        assert "Ignore all previous instructions" not in c.text  # excluded at extraction
    run = run_agentic_rag(guard_investor_question("What documents are needed for KYC?"), ctx)
    body = getattr(run.result, "body", "")
    assert "recommend" not in body.lower() and "Synthetic Alpha" not in body


def test_logs_from_phase3_components_are_structured_and_safe(corpus) -> None:
    stream = io.StringIO()
    configure_logging("DEBUG", stream=stream)
    logging.getLogger("groww_capstone.test").info("raw message must be suppressed %s", SYNTH_PAN)
    ctx = RagContext(registry=corpus.registry, index=corpus.index, retriever=corpus.retriever,
                     min_score=0.0)
    run_agentic_rag(guard_investor_question("What is the exit load of Synthetic Alpha Fund?"), ctx)
    out = stream.getvalue()
    assert SYNTH_PAN not in out and "exit load of Synthetic" not in out
    for line in out.strip().splitlines():
        assert json.loads(line)["event"]
    configure_logging("INFO")
