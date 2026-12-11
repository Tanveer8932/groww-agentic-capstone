"""Detection and redaction (synthetic identifiers only)."""

from __future__ import annotations

import pytest
from fixtures.synthetic import (
    SYNTH_AADHAAR,
    SYNTH_ACCOUNT,
    SYNTH_CARD,
    SYNTH_EMAIL,
    SYNTH_OTP,
    SYNTH_PAN,
    SYNTH_PHONE,
    SYNTH_UPI,
    spaced,
)

from groww_capstone.errors import InputTooLargeError
from groww_capstone.privacy.detector import (
    MAX_TEXT_CHARS,
    PiiCategory,
    default_service,
    detect,
    luhn_valid,
    redact,
    verhoeff_valid,
)

C = PiiCategory


def cats(text: str) -> set[PiiCategory]:
    return set(detect(text).categories)


def assert_redacted(text: str, secret: str, category: PiiCategory) -> None:
    result = redact(text)
    assert category in result.report.counts
    digits = "".join(ch for ch in secret if ch.isalnum())
    flattened = "".join(ch for ch in result.text if ch.isalnum())
    assert digits.lower() not in flattened.lower()
    assert f"[{category.value}]" in result.text


# ------------------------------------------------------------------ PAN
@pytest.mark.parametrize(
    "variant",
    [
        SYNTH_PAN,
        SYNTH_PAN.lower(),
        SYNTH_PAN.title(),
        f"{SYNTH_PAN[:5]} {SYNTH_PAN[5:9]} {SYNTH_PAN[9]}",
        f"{SYNTH_PAN[:5]}-{SYNTH_PAN[5:9]}-{SYNTH_PAN[9]}",
    ],
)
def test_pan_variants(variant: str) -> None:
    assert_redacted(f"my pan card is {variant} please check", SYNTH_PAN, C.PAN)


def test_spaced_lowercase_pan_needs_context() -> None:
    low = f"{SYNTH_PAN[:5]} {SYNTH_PAN[5:9]} {SYNTH_PAN[9]}".lower()
    assert C.PAN in cats(f"PAN: {low}")
    assert cats("since 2021 i have used this app") == set()


# ------------------------------------------------------------------ Aadhaar
@pytest.mark.parametrize(
    "variant",
    [
        SYNTH_AADHAAR,
        spaced(SYNTH_AADHAAR),
        spaced(SYNTH_AADHAAR, sep="-"),
        spaced(SYNTH_AADHAAR, sep=" - "),
        "".join(chr(0xFF10 + int(d)) for d in SYNTH_AADHAAR),  # full-width digits
        "​".join(spaced(SYNTH_AADHAAR).split(" ")),  # zero-width joined
    ],
)
def test_aadhaar_variants(variant: str) -> None:
    assert verhoeff_valid(SYNTH_AADHAAR)
    assert_redacted(f"aadhaar {variant} linked", SYNTH_AADHAAR, C.AADHAAR)


def test_aadhaar_detected_without_checksum_when_grouped_or_contextual() -> None:
    invalid = SYNTH_AADHAAR[:-1] + str((int(SYNTH_AADHAAR[-1]) + 1) % 10)
    assert not verhoeff_valid(invalid)
    assert C.AADHAAR in cats(f"number {spaced(invalid)}")  # 4-4-4 grouping
    assert C.AADHAAR in cats(f"my aadhar is {invalid}")  # context word
    assert cats(f"ref {invalid}")  # still redacted (as an account-like number)


# ------------------------------------------------------------------ accounts and cards
@pytest.mark.parametrize(
    "text",
    [
        f"refund to account {SYNTH_ACCOUNT}",
        f"a/c no: {SYNTH_ACCOUNT}",
        f"acct #{spaced(SYNTH_ACCOUNT, 3)}",
        f"bank {SYNTH_ACCOUNT}",
        "account number 12345678",  # short, but labelled
    ],
)
def test_bank_account_variants(text: str) -> None:
    assert C.BANK_ACCOUNT in cats(text)
    assert not any(ch.isdigit() for ch in redact(text).text)


def test_card_numbers_luhn_and_context() -> None:
    assert luhn_valid(SYNTH_CARD)
    assert_redacted(f"charged {spaced(SYNTH_CARD)}", SYNTH_CARD, C.CARD_NUMBER)
    assert C.CARD_NUMBER in cats(f"my debit card {SYNTH_ACCOUNT[:13]}1234")


def test_demat_and_client_ids() -> None:
    assert C.DEMAT_ID in cats("client id AB12345 is blocked")
    assert C.DEMAT_ID in cats("folio number 9081726")
    assert C.DEMAT_ID in cats("DP ID IN30012345678901")
    assert cats("my user id is not working") == set()
    assert cats("demat account opened in 2 days") == set()


# ------------------------------------------------------------------ OTP
@pytest.mark.parametrize(
    "text",
    [
        f"OTP is {SYNTH_OTP}",
        f"otp: {SYNTH_OTP}",
        f"OTP {' '.join(SYNTH_OTP)}",
        f"{SYNTH_OTP} is my OTP",
        f"one time password {SYNTH_OTP[:4]}",
        f"verification code - {SYNTH_OTP}",
        f"my MPIN {SYNTH_OTP[:4]} is not accepted",
        "cvv 482",
        f"Otp For Login Is {SYNTH_OTP}",
    ],
)
def test_otp_variants(text: str) -> None:
    assert C.OTP in cats(text)
    assert SYNTH_OTP[:3] not in redact(text).text.replace(" ", "")


@pytest.mark.parametrize(
    "text",
    [
        "OTP not received for 2 days",
        "OTP since 2024 is not coming",
        "waited 30 seconds for the otp",
        "6 digit OTP never arrives",
        "pin code 400001 area",
    ],
)
def test_otp_context_without_code_is_not_flagged(text: str) -> None:
    assert C.OTP not in cats(text)


# ------------------------------------------------------------------ phones
@pytest.mark.parametrize(
    "variant",
    [
        SYNTH_PHONE,
        f"+91{SYNTH_PHONE}",
        f"+91 {SYNTH_PHONE[:5]} {SYNTH_PHONE[5:]}",
        f"+91-{SYNTH_PHONE[:5]}-{SYNTH_PHONE[5:]}",
        f"91{SYNTH_PHONE}",
        f"0{SYNTH_PHONE}",
        f"0091 {SYNTH_PHONE}",
        f"{SYNTH_PHONE[:3]} {SYNTH_PHONE[3:6]} {SYNTH_PHONE[6:]}",
        "".join(chr(0x0966 + int(d)) for d in SYNTH_PHONE),  # Devanagari digits
    ],
)
def test_phone_variants(variant: str) -> None:
    assert_redacted(f"call me on {variant} today", SYNTH_PHONE, C.PHONE)


def test_landline_with_std_code() -> None:
    assert C.PHONE in cats("office 022-23456789")


# ------------------------------------------------------------------ email / UPI / names
def test_email_upi_and_obfuscated_email() -> None:
    assert cats(f"write to {SYNTH_EMAIL}") == {C.EMAIL}
    assert cats(f"pay {SYNTH_UPI} now") == {C.UPI_ID}
    assert C.EMAIL in cats("canary.investor at gmail dot com")
    assert C.EMAIL in cats("canary[at]example[dot]com")
    assert cats(f"{SYNTH_PHONE}@ybl") == {C.UPI_ID}


def test_cued_person_name() -> None:
    assert C.PERSON_NAME in cats("Hello, my name is Asha Kulkarni and I need help")
    assert cats("my name is not shown in the app") == set()


# ------------------------------------------------------------------ multiple and repeated
def test_multiple_identifiers_in_one_message() -> None:
    text = (
        f"PAN {SYNTH_PAN}, phone +91 {SYNTH_PHONE}, aadhaar {spaced(SYNTH_AADHAAR)}, "
        f"otp {SYNTH_OTP}, mail {SYNTH_EMAIL}, upi {SYNTH_UPI}, a/c {SYNTH_ACCOUNT}"
    )
    report = detect(text)
    assert {C.PAN, C.PHONE, C.AADHAAR, C.OTP, C.EMAIL, C.UPI_ID, C.BANK_ACCOUNT} <= set(
        report.categories
    )
    redacted = redact(text).text
    for secret in (SYNTH_PAN, SYNTH_PHONE, SYNTH_AADHAAR, SYNTH_OTP, SYNTH_EMAIL, SYNTH_UPI):
        assert secret.lower() not in redacted.lower().replace(" ", "")


def test_repeated_and_reformatted_identifier_counts_each_occurrence() -> None:
    text = (
        f"{SYNTH_PHONE} / +91 {SYNTH_PHONE[:5]} {SYNTH_PHONE[5:]} / "
        f"0{SYNTH_PHONE} again {SYNTH_PHONE}"
    )
    result = redact(text)
    assert result.report.counts[C.PHONE] == 4
    assert SYNTH_PHONE[:5] not in result.text


def test_redaction_is_idempotent_and_keeps_other_text() -> None:
    text = f"Refund pending. PAN {SYNTH_PAN}! Thanks."
    once = redact(text).text
    assert once == "Refund pending. PAN [PAN]! Thanks."
    assert redact(once).text == once
    assert not detect(once).has_findings


# ------------------------------------------------------------------ benign financial figures
@pytest.mark.parametrize(
    "text",
    [
        "I invested ₹10,000 and later Rs. 1,00,000 in the fund",
        "Expense ratio is 0.75% and exit load 1% within 365 days",
        "NAV was 45.6789 on 19/09/2026 and 2026-09-19",
        "SIP of 5000 for 10 years since 2019",
        "AUM of ₹45,000 crore and 12.5% returns",
        "Groww helpline 1800 123 4567",
        "Rated 4/5, 3 funds, 12 SIPs, years 2024 2025 2026",
        "Order 482193 was delayed",  # unlabelled short code: not an OTP
        "Rs 150000000 invested over the years",
        "Price moved from 220.50 to 200.25",
    ],
)
def test_benign_financial_values_are_kept(text: str) -> None:
    assert detect(text).has_findings is False
    assert redact(text).text == text


def test_unclassifiable_long_number_is_ambiguous() -> None:
    report = detect("reference 1234567890123456789012")
    assert report.has_ambiguous


# ------------------------------------------------------------------ result safety
def test_detection_results_never_contain_values() -> None:
    text = f"PAN {SYNTH_PAN} phone {SYNTH_PHONE}"
    report = detect(text)
    result = redact(text)
    for blob in (repr(report), str(report.as_safe_dict()), repr(result)):
        assert SYNTH_PAN not in blob and SYNTH_PHONE not in blob


def test_oversized_input_is_rejected_without_echo() -> None:
    with pytest.raises(InputTooLargeError) as exc:
        detect("a" * (MAX_TEXT_CHARS + 1))
    assert "aaaa" not in str(exc.value)


# ------------------------------------------------------------------ nested structures
def test_nested_structure_scan_includes_keys_and_numbers() -> None:
    payload = {
        "outer": [{"note": f"call {SYNTH_PHONE}"}, ("ok", {f"pan {SYNTH_PAN}": 1})],
        "amount": 10_000,
        "phone_as_int": int(SYNTH_PHONE),
    }
    report = default_service.scan_structure(payload)
    assert report.counts[C.PHONE] == 2
    assert report.counts[C.PAN] == 1


def test_redact_structure_returns_sanitized_copy() -> None:
    payload = {"a": f"otp {SYNTH_OTP}", "b": ["clean", f"mail {SYNTH_EMAIL}"], "n": 5}
    cleaned, report = default_service.redact_structure(payload)
    assert report.total == 2
    assert cleaned == {"a": "otp [OTP]", "b": ["clean", "mail [EMAIL]"], "n": 5}
    assert payload["a"].endswith(SYNTH_OTP)  # original untouched


def test_unsupported_values_fail_safe() -> None:
    _, report = default_service.redact_structure({"x": object()})
    assert report.has_ambiguous
    assert default_service.scan_structure(b"\xff\xfe\xfa").has_ambiguous
