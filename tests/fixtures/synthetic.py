"""Synthetic identifier builders. Every value here is generated, not real.

Values are built at runtime (checksums computed) so tests never depend on a real identifier.
Test output must never print them; assertions compare membership only.
"""

from __future__ import annotations

from groww_capstone.privacy.detector import luhn_valid, verhoeff_check_digit


def aadhaar(prefix11: str = "28473615092") -> str:
    """12-digit number with a valid Verhoeff check digit (synthetic)."""
    return prefix11 + verhoeff_check_digit(prefix11)


def luhn_card(prefix15: str = "400000123456789") -> str:
    for d in "0123456789":
        if luhn_valid(prefix15 + d):
            return prefix15 + d
    raise AssertionError("unreachable")


def non_luhn(digits: str) -> str:
    """Adjust the last digit so the number is NOT Luhn-valid (so it classifies as an account)."""
    for d in "0123456789":
        candidate = digits[:-1] + d
        if not luhn_valid(candidate):
            return candidate
    raise AssertionError("unreachable")


SYNTH_PAN = "QWXRT4821K"
SYNTH_PHONE = "9123405678"
SYNTH_ACCOUNT = non_luhn("50200077713579")
SYNTH_OTP = "738204"
SYNTH_EMAIL = "canary.investor@example.com"
SYNTH_UPI = "canaryinvestor@okexamplebank"
SYNTH_AADHAAR = aadhaar()
SYNTH_CARD = luhn_card()

#: Canary values for the end-to-end privacy test, with the formatting used to inject them.
CANARIES: dict[str, str] = {
    "pan": SYNTH_PAN,
    "aadhaar": SYNTH_AADHAAR,
    "account": SYNTH_ACCOUNT,
    "phone": SYNTH_PHONE,
    "otp": SYNTH_OTP,
    "email": SYNTH_EMAIL,
    "upi": SYNTH_UPI,
    "card": SYNTH_CARD,
}


def spaced(digits: str, group: int = 4, sep: str = " ") -> str:
    return sep.join(digits[i : i + group] for i in range(0, len(digits), group))
