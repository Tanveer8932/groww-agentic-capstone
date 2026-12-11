"""Central detection and redaction of sensitive identifiers.

Adapted (reimplemented) from the rule set in ``groww-review-agent/src/groww_pulse/preprocessing/
pii.py`` — see docs/reuse-inventory.md. Differences from the original:

* OTP / PIN / CVV codes are detected when labelled by a nearby cue (the original kept OTPs).
* Detection runs on a normalised copy of the text (NFKC, non-ASCII digits folded to ASCII,
  zero-width characters removed, Unicode dashes folded) and maps spans back to the original, so
  ``９８７６５４３２１０`` or ``98765\u200b43210`` are found.
* Numbers are classified by length, prefix, checksum, grouping, *and* context words, so no single
  regex or checksum decides alone.
* Ordinary financial figures (``₹10,000``, ``1,00,000``, ``0.75%``, dates, years, toll-free
  numbers) are left alone; long unformatted numbers that cannot be classified are reported as
  ``AMBIGUOUS_NUMBER`` so callers can fail safely.
* Results never contain the matched value: callers receive category counts only. Spans exist only
  inside this module.

Known limitations (also in docs/security.md §11): spelled-out numbers, digits written with letters,
identifiers split across many words, uncued personal names, and non-Latin scripts are not reliably
detected. This is a best-effort, conservative rule set — not a proof of universal detection.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from groww_capstone.errors import InputTooLargeError

PRIVACY_RULES_VERSION = "2"
MAX_TEXT_CHARS = 200_000


class PiiCategory(StrEnum):
    EMAIL = "EMAIL"
    UPI_ID = "UPI_ID"
    PERSON_NAME = "PERSON_NAME"
    PAN = "PAN"
    AADHAAR = "AADHAAR"
    BANK_ACCOUNT = "BANK_ACCOUNT"
    DEMAT_ID = "DEMAT_ID"
    CARD_NUMBER = "CARD_NUMBER"
    OTP = "OTP"
    PHONE = "PHONE"
    AMBIGUOUS_NUMBER = "AMBIGUOUS_NUMBER"


#: Categories that mean "we could not classify this safely".
AMBIGUOUS_CATEGORIES = frozenset({PiiCategory.AMBIGUOUS_NUMBER})


def placeholder(category: PiiCategory) -> str:
    return f"[{category.value}]"


PLACEHOLDER_RE = re.compile(r"\[(?:" + "|".join(c.value for c in PiiCategory) + r")\]")


# ------------------------------------------------------------------ public result types
@dataclass(frozen=True, slots=True)
class DetectionReport:
    """Category counts only. Never holds values, spans, or surrounding text."""

    counts: Mapping[PiiCategory, int]

    @classmethod
    def from_counter(cls, counter: Mapping[PiiCategory, int]) -> DetectionReport:
        ordered = {c: counter[c] for c in PiiCategory if counter.get(c)}
        return cls(MappingProxyType(ordered))

    @classmethod
    def empty(cls) -> DetectionReport:
        return cls(MappingProxyType({}))

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def has_findings(self) -> bool:
        return self.total > 0

    @property
    def has_ambiguous(self) -> bool:
        return any(c in AMBIGUOUS_CATEGORIES for c in self.counts)

    @property
    def categories(self) -> tuple[PiiCategory, ...]:
        return tuple(self.counts)

    def as_safe_dict(self) -> dict[str, int]:
        return {c.value: n for c, n in self.counts.items()}

    def merge(self, other: DetectionReport) -> DetectionReport:
        merged: Counter[PiiCategory] = Counter(self.counts)
        merged.update(other.counts)
        return DetectionReport.from_counter(merged)

    def __repr__(self) -> str:  # explicit: counts only
        return f"DetectionReport({self.as_safe_dict()})"


@dataclass(frozen=True, slots=True)
class RedactionResult:
    text: str
    report: DetectionReport

    def __repr__(self) -> str:  # never echo text
        return f"RedactionResult(chars={len(self.text)}, report={self.report!r})"


# ------------------------------------------------------------------ checksums
_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)
_VERHOEFF_INV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def verhoeff_valid(digits: str) -> bool:
    check = 0
    for i, ch in enumerate(reversed(digits)):
        check = _VERHOEFF_D[check][_VERHOEFF_P[i % 8][int(ch)]]
    return check == 0


def verhoeff_check_digit(digits: str) -> str:
    """Check digit to append to ``digits`` (used to build synthetic test fixtures)."""
    check = 0
    for i, ch in enumerate(reversed(digits)):
        check = _VERHOEFF_D[check][_VERHOEFF_P[(i + 1) % 8][int(ch)]]
    return str(_VERHOEFF_INV[check])


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        value = int(ch)
        if i % 2 == 1:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


# ------------------------------------------------------------------ normalisation
_ZERO_WIDTH = frozenset("\u200b\u200c\u200d\u2060\ufeff\u00ad\u180e")
_DASHES = frozenset("\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe63\uff0d")


def _normalise(text: str) -> tuple[str, list[int]]:
    """Normalised text plus, for each normalised char, the index of its original char."""
    out: list[str] = []
    index: list[int] = []
    for i, ch in enumerate(text):
        if ch in _ZERO_WIDTH:
            continue
        if ch.isdigit() and not ("0" <= ch <= "9"):
            try:
                mapped = str(unicodedata.digit(ch))
            except (TypeError, ValueError):
                mapped = unicodedata.normalize("NFKC", ch)
        else:
            mapped = unicodedata.normalize("NFKC", ch)
        for c in mapped:
            out.append("-" if c in _DASHES else c)
            index.append(i)
    return "".join(out), index


# ------------------------------------------------------------------ patterns
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_EMAIL_OBFUSCATED_RE = re.compile(
    r"(?i)\b[A-Za-z0-9._%+-]+"
    r"(?:\s*(?:\[at\]|\(at\)|\{at\})\s*[A-Za-z0-9-]+\s*(?:\[dot\]|\(dot\)|\{dot\}|\.)\s*"
    r"(?:co\.in|[a-z]{2,6})"
    r"|\s+at\s+(?:gmail|yahoo|outlook|hotmail|rediffmail|icloud|protonmail|ymail|live)"
    r"\s*(?:\s+dot\s+|\.)\s*(?:co\.in|com|in))\b"
)
_UPI_RE = re.compile(r"(?<![\w.@-])[A-Za-z0-9._-]{2,256}@[A-Za-z][A-Za-z0-9]{1,63}\b(?!\.\w)")
_NAME_CUE_RE = re.compile(
    r"(?i:\bmy\s+(?:full\s+|real\s+)?name\s+is|\bmyself)\s+([A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+){0,2})"
)
_NSDL_RE = re.compile(r"(?i)\bIN[ -]?\d{6}[ -]?\d{8}\b")
_ACCOUNT_CTX_RE = re.compile(
    r"(?i)\b(?:a/c|acc(?:oun)?t|acct|account)\s*(?:no\.?|number|num|#)?\s*(?:is|:|-|=)?\s*"
    r"([A-Z]{0,4}\d[\d \-]{3,24}\d)"
)
_DEMAT_CTX_RE = re.compile(
    r"(?i)\b(?:(?:client|customer|user|demat|trading|bo|dp)\s*"
    r"(?:id|code|no\.?|number|account|a/c)|ucc|folio|crn)\s*(?:no\.?|number)?\s*(?:is|:|-|#|=)?\s*"
    r"(?=[A-Z0-9]*\d[A-Z0-9]*\d[A-Z0-9]*\d)([A-Z0-9]{4,20})\b"
)
_PAN_COMPACT_RE = re.compile(r"(?i)(?<![a-z0-9])[a-z]{5}\d{4}[a-z](?![a-z0-9])")
_PAN_SPACED_RE = re.compile(
    r"(?i)\bpan\b[^.\n]{0,24}?(?<![a-z0-9])"
    r"([a-z]{5}[ \-]+\d{4}[ \-]*[a-z]|[a-z]{5}[ \-]*\d{4}[ \-]+[a-z])(?![a-z0-9])"
)
#: Upper-case PAN written with separators but no cue ("ABCDE 1234 F"). Case-sensitive, so ordinary
#: prose ("Since 2021 I") is not matched; all-caps prose may be (a conservative false positive).
_PAN_UPPER_SPACED_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}[ \-]\d{4}[ \-]?[A-Z](?![A-Za-z0-9])")
_OTP_CUE_RE = re.compile(
    r"(?i)\b(?:otp|one[\s-]?time[\s-]?pass(?:word|code)|verification\s+code|security\s+code"
    r"|auth(?:entication)?\s+code|login\s+code|passcode|m-?pin|t-?pin|upi\s+pin|atm\s+pin"
    r"|pin(?!\s*-?\s*code|code)|cvv2?|cvc)\b"
)
#: A run of digits optionally separated by up to three spaces or hyphens, not the fractional or
#: grouped tail of a larger number.
_RUN_RE = re.compile(r"(?<!\d)(?<!\d[.,])(\+ ?)?\d(?:[ \-]{1,3}\d|\d)*")
_DATE_RE = re.compile(
    r"(?<!\d)(?:(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})|(\d{1,2})[-/.](\d{1,2})[-/.](\d{2}|\d{4}))(?!\d)"
)
_CURRENCY_BEFORE_RE = re.compile(r"(?i)(?:₹|\brs\.?|\binr|\$|\brupees?)\s*$")
_UNIT_AFTER_RE = re.compile(
    r"(?i)^\s*(?:%|percent\b|crores?\b|cr\b|lakhs?\b|lacs?\b|rupees\b|rs\b|units\b|shares\b)"
)
_DECIMAL_AFTER_RE = re.compile(r"^[.,]\d")
_YEAR_RE = re.compile(r"^(?:19|20)\d\d$")
_AADHAAR_CTX_RE = re.compile(r"(?i)\b(?:aadhaa?r|adhaa?r|uidai|uid|vid)\b")
_CARD_CTX_RE = re.compile(r"(?i)\b(?:card|debit|credit|visa|mastercard|rupay)\b")
_TEMPORAL_RE = re.compile(
    r"(?i)\b(?:since|in|after|before|from|till|until|by|during|year|of)\b"
)
_SENTENCE_END = re.compile(r"[.!?\n]")


@dataclass(frozen=True, slots=True)
class _Finding:
    start: int
    end: int
    category: PiiCategory


class _Claims:
    def __init__(self) -> None:
        self.items: list[_Finding] = []

    def free(self, start: int, end: int) -> bool:
        return all(end <= f.start or start >= f.end for f in self.items)

    def add(self, start: int, end: int, category: PiiCategory) -> bool:
        if start >= end or not self.free(start, end):
            return False
        self.items.append(_Finding(start, end, category))
        return True


def _mask_spans(text: str, spans: Iterable[tuple[int, int]], char: str = "x") -> str:
    chars = list(text)
    for s, e in spans:
        for i in range(s, e):
            chars[i] = char
    return "".join(chars)


def _valid_date(match: re.Match[str]) -> bool:
    if match.group(1):
        month, day = int(match.group(2)), int(match.group(3))
    else:
        day, month = int(match.group(4)), int(match.group(5))
    return 1 <= month <= 12 and 1 <= day <= 31


def _classify_run(norm: str, start: int, end: int) -> PiiCategory | None:
    raw = norm[start:end]
    digits = re.sub(r"\D", "", raw)
    n = len(digits)
    has_plus = raw.startswith("+")
    groups = [g for g in re.split(r"[ \-]+", raw.lstrip("+ ")) if g]
    before = norm[max(0, start - 12) : start]
    after = norm[end : end + 14]
    context = norm[max(0, start - 40) : start]

    if n < 4:
        return None
    if len(groups) >= 2 and all(_YEAR_RE.match(g) for g in groups):
        return None  # a list of years ("2024 2025")
    if digits.startswith(("1800", "1860")) and n in (10, 11):
        return None  # public toll-free numbers
    financial = bool(_CURRENCY_BEFORE_RE.search(before) or _UNIT_AFTER_RE.match(after))
    if _DECIMAL_AFTER_RE.match(after) and not has_plus:
        financial = True
    if financial:
        return None if n <= 12 else PiiCategory.AMBIGUOUS_NUMBER
    if n <= 8:
        if has_plus and n >= 7:
            return PiiCategory.PHONE
        return None  # short numbers; OTPs are handled by the cue rule
    # ---- phones
    if has_plus and n <= 15:
        return PiiCategory.PHONE
    if n == 10 and digits[0] in "6789":
        return PiiCategory.PHONE
    if n == 11 and digits[0] == "0" and digits[1] in "6789":
        return PiiCategory.PHONE
    if n == 12 and digits.startswith("91") and digits[2] in "6789":
        return PiiCategory.PHONE
    if n == 14 and digits.startswith("0091") and digits[4] in "6789":
        return PiiCategory.PHONE
    if n in (10, 11) and digits[0] == "0" and len(groups) >= 2:
        return PiiCategory.PHONE  # landline with STD code
    # ---- Aadhaar (12 digits, or 16-digit VID with context)
    if n == 12:
        grouped = [len(g) for g in groups] == [4, 4, 4]
        if verhoeff_valid(digits) or grouped or _AADHAAR_CTX_RE.search(context):
            return PiiCategory.AADHAAR
        return PiiCategory.BANK_ACCOUNT
    if n == 16 and _AADHAAR_CTX_RE.search(context):
        return PiiCategory.AADHAAR
    # ---- cards
    if 13 <= n <= 19 and (luhn_valid(digits) or _CARD_CTX_RE.search(context)):
        return PiiCategory.CARD_NUMBER
    if 9 <= n <= 18:
        return PiiCategory.BANK_ACCOUNT
    return PiiCategory.AMBIGUOUS_NUMBER


_REPEAT_GAP = re.compile(r"(?i)^[\s,;/&|\-]*(?:and|or|again|repeat(?:ed)?|twice)?[\s,;/&|\-]*$")


def _is_financial_context(norm: str, start: int, end: int) -> bool:
    return bool(_CURRENCY_BEFORE_RE.search(norm[max(0, start - 12) : start])
                or _UNIT_AFTER_RE.match(norm[end : end + 14]))


def _otp_findings(norm: str, work: str, claims: _Claims) -> None:
    for cue in _OTP_CUE_RE.finditer(norm):
        short_cue = cue.group(0).lower().startswith(("cvv", "cvc"))
        min_len = 3 if short_cue else 4
        # number(s) after the cue: "OTP is 482193", "otp code: 4821", "OTP 482193 482193"
        window_end = cue.end() + 32
        prev_end = None
        for run in _RUN_RE.finditer(work, cue.end()):
            if prev_end is None:
                if run.start() >= window_end:
                    break
                filler = norm[cue.end() : run.start()]
                if _SENTENCE_END.search(filler) or len(filler.split()) > 4:
                    break
            elif not _REPEAT_GAP.match(norm[prev_end : run.start()]):
                break  # only directly repeated values continue the OTP
            digits = re.sub(r"\D", "", run.group(0))
            groups = run.group(0).split()
            repeated = len(groups) > 1 and len(set(groups)) == 1 and (
                min_len <= len(groups[0]) <= 8 and groups[0].isdigit())
            if not (min_len <= len(digits) <= 8) and not repeated:
                break
            if prev_end is None and len(digits) == 4 and _YEAR_RE.match(digits) and (
                _TEMPORAL_RE.search(norm[cue.end() : run.start()])
            ):
                break
            claims.add(run.start(), run.end(), PiiCategory.OTP)
            prev_end = run.end()
        # number before the cue, including reordered phrasings:
        # "482193 is my OTP", "482193 - use this as the one time password", "482193 was the OTP I got"
        window_start = max(0, cue.start() - 48)
        last = None
        for run in _RUN_RE.finditer(work, window_start, cue.start()):
            last = run
        if last is not None:
            between = norm[last.end() : cue.start()]
            tight = re.fullmatch(r"(?i)\s*(?:is|was|as|=|:|-)?\s*(?:my|the|your|our)?\s*", between)
            loose = (len(between.split()) <= 6 and not _SENTENCE_END.search(between)
                     and not _is_financial_context(norm, last.start(), last.end()))
            if tight or loose:
                digits = re.sub(r"\D", "", last.group(0))
                if min_len <= len(digits) <= 8 and not (
                    len(digits) == 4 and _YEAR_RE.match(digits) and not tight
                ):
                    claims.add(last.start(), last.end(), PiiCategory.OTP)


_DIGIT_WORDS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
                "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"}
_SPELLED_RUN_RE = re.compile(
    r"(?i)\b(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
    r"(?:[\s,\-]+(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)){3,}\b")
_SENSITIVE_CUES: tuple[tuple[re.Pattern[str], PiiCategory], ...] = (
    (_OTP_CUE_RE, PiiCategory.OTP),
    (_AADHAAR_CTX_RE, PiiCategory.AADHAAR),
    (re.compile(r"(?i)\bpan\b"), PiiCategory.PAN),
    (_CARD_CTX_RE, PiiCategory.CARD_NUMBER),
    (re.compile(r"(?i)\b(?:a/c|account|acct|ifsc|bank)\b"), PiiCategory.BANK_ACCOUNT),
    (re.compile(r"(?i)\b(?:phone|mobile|cell|whatsapp|call me|contact)\b"), PiiCategory.PHONE),
    (re.compile(r"(?i)\b(?:folio|client\s*id|demat|dp\s*id|ucc)\b"), PiiCategory.DEMAT_ID),
)


def _spelled_findings(norm: str, claims: _Claims) -> None:
    """Identifiers written as number words ("four eight two one nine three")."""
    for m in _SPELLED_RUN_RE.finditer(norm):
        count = len(re.findall(r"[a-z]+", m.group(0).lower()))
        context = norm[max(0, m.start() - 48) : m.start()]
        category = next((cat for rx, cat in _SENSITIVE_CUES if rx.search(context)), None)
        if category is not None:
            claims.add(m.start(), m.end(), category)
        elif count >= 6:
            claims.add(m.start(), m.end(), PiiCategory.AMBIGUOUS_NUMBER)


#: PAN / Aadhaar written with unusual separators ("ABCDE.1234.F", "A B C D E 1 2 3 4 F",
#: "1234.5678.9012"). Upper-case only for PAN without a cue (avoids prose like "about 2000 a").
_PAN_SEPARATED_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Z](?:[\s._/\-]?[A-Z]){4}[\s._/\-]?\d(?:[\s._/\-]?\d){3}[\s._/\-]?[A-Z]"
    r"(?![A-Za-z0-9])")
_PAN_SEPARATED_CUED_RE = re.compile(
    r"(?i)\bpan\b[^.\n]{0,24}?(?<![a-z0-9])([a-z](?:[\s._/\-]?[a-z]){4}[\s._/\-]?\d"
    r"(?:[\s._/\-]?\d){3}[\s._/\-]?[a-z])(?![a-z0-9])")
_AADHAAR_SEPARATED_RE = re.compile(r"(?<![\d.])\d{4}([._/])\d{4}\1\d{4}(?![\d.])")
_STANDALONE_CODE_RE = re.compile(r"^\W*(\d(?:[\s\-]?\d){3,7})\W*$")
_BENIGN_LABEL_RE = re.compile(
    r"(?i)\b(?:order|ticket|complaint|request|reference|ref|txn|transaction|invoice|scheme code|"
    r"amfi code|pin\s?code|pincode)\b\s*(?:no\.?|number|#|id)?\s*[:#-]?\s*$")
_SHORT_MESSAGE_WORDS = 6


def _structural_findings(norm: str, claims: _Claims) -> None:
    for m in _PAN_SEPARATED_RE.finditer(norm):
        claims.add(m.start(), m.end(), PiiCategory.PAN)
    for m in _PAN_SEPARATED_CUED_RE.finditer(norm):
        claims.add(m.start(1), m.end(1), PiiCategory.PAN)
    for m in _AADHAAR_SEPARATED_RE.finditer(norm):
        claims.add(m.start(), m.end(), PiiCategory.AADHAAR)


def _short_message_findings(norm: str, work: str, claims: _Claims) -> None:
    """Fail closed on short messages that carry an unlabelled code.

    "482193" on its own, or "here it is 482193", is most likely an OTP/PIN typed into the wrong
    box. Long texts are unaffected (circular numbers, PIN codes in addresses, etc.)."""
    standalone = _STANDALONE_CODE_RE.match(work)  # dates and claimed spans are masked in work
    if standalone:
        digits = re.sub(r"\D", "", standalone.group(1))
        if not (len(digits) == 4 and _YEAR_RE.match(digits)) and not _is_financial_context(
            norm, standalone.start(1), standalone.end(1)
        ):
            claims.add(standalone.start(1), standalone.end(1), PiiCategory.AMBIGUOUS_NUMBER)
        return
    if len(norm.split()) > _SHORT_MESSAGE_WORDS:
        return
    for run in _RUN_RE.finditer(work):
        digits = re.sub(r"\D", "", run.group(0))
        if len(digits) != 6 or _is_financial_context(norm, run.start(), run.end()):
            continue
        if _BENIGN_LABEL_RE.search(norm[max(0, run.start() - 24) : run.start()]):
            continue  # explicitly labelled reference ("Order 482193", "ticket no. 482193")
        claims.add(run.start(), run.end(), PiiCategory.AMBIGUOUS_NUMBER)


def _find(norm: str, *, short_message: bool = True) -> list[_Finding]:
    claims = _Claims()

    for m in _EMAIL_RE.finditer(norm):
        claims.add(m.start(), m.end(), PiiCategory.EMAIL)
    for m in _EMAIL_OBFUSCATED_RE.finditer(norm):
        claims.add(m.start(), m.end(), PiiCategory.EMAIL)
    for m in _UPI_RE.finditer(norm):
        claims.add(m.start(), m.end(), PiiCategory.UPI_ID)
    for m in _NAME_CUE_RE.finditer(norm):
        claims.add(m.start(1), m.end(1), PiiCategory.PERSON_NAME)
    for m in _NSDL_RE.finditer(norm):
        claims.add(m.start(), m.end(), PiiCategory.DEMAT_ID)
    for m in _PAN_COMPACT_RE.finditer(norm):
        claims.add(m.start(), m.end(), PiiCategory.PAN)
    for m in _PAN_SPACED_RE.finditer(norm):
        claims.add(m.start(1), m.end(1), PiiCategory.PAN)
    for m in _PAN_UPPER_SPACED_RE.finditer(norm):
        claims.add(m.start(), m.end(), PiiCategory.PAN)
    for m in _ACCOUNT_CTX_RE.finditer(norm):
        if len(re.sub(r"\D", "", m.group(1))) >= 5:
            claims.add(m.start(1), m.end(1), PiiCategory.BANK_ACCOUNT)
    for m in _DEMAT_CTX_RE.finditer(norm):
        claims.add(m.start(1), m.end(1), PiiCategory.DEMAT_ID)
    _structural_findings(norm, claims)
    _spelled_findings(norm, claims)

    # Mask already-claimed spans and calendar dates so digit runs cannot cross them.
    dates = [(m.start(), m.end()) for m in _DATE_RE.finditer(norm) if _valid_date(m)]
    work = _mask_spans(norm, [(f.start, f.end) for f in claims.items] + dates)

    _otp_findings(norm, work, claims)
    # A value already identified as an OTP is an OTP wherever else it is repeated.
    otp_values = {re.sub(r"\D", "", norm[f.start:f.end]) for f in claims.items
                  if f.category is PiiCategory.OTP}
    work = _mask_spans(work, [(f.start, f.end) for f in claims.items])
    if otp_values:
        for run in _RUN_RE.finditer(work):
            if re.sub(r"\D", "", run.group(0)) in otp_values:
                claims.add(run.start(), run.end(), PiiCategory.OTP)
        work = _mask_spans(work, [(f.start, f.end) for f in claims.items])
    if short_message:
        _short_message_findings(norm, work, claims)
    work = _mask_spans(work, [(f.start, f.end) for f in claims.items])

    for run in _RUN_RE.finditer(work):
        category = _classify_run(work, run.start(), run.end())
        if category is not None:
            claims.add(run.start(), run.end(), category)

    return sorted(claims.items, key=lambda f: f.start)


# ------------------------------------------------------------------ service
class PrivacyService:
    """Detect, redact, and validate (nested) content. Stateless and thread-safe."""

    rules_version = PRIVACY_RULES_VERSION

    def _findings(self, text: str, *, short_message: bool = True
                  ) -> tuple[list[_Finding], list[int]]:
        if len(text) > MAX_TEXT_CHARS:
            raise InputTooLargeError(details={"max_chars": MAX_TEXT_CHARS})
        norm, index = _normalise(text)
        return _find(norm, short_message=short_message), index

    def detect(self, text: str) -> DetectionReport:
        # A numeric leaf of a structure (an offset, a count) is not a typed message, so the
        # short-message heuristics do not apply to it; every other rule does.
        findings, _ = self._findings(text, short_message=not isinstance(text, _NumericLeaf))
        return DetectionReport.from_counter(Counter(f.category for f in findings))

    def contains_sensitive(self, text: str) -> bool:
        return self.detect(text).has_findings

    def redact(self, text: str) -> RedactionResult:
        findings, index = self._findings(text)
        if not findings:
            return RedactionResult(text, DetectionReport.empty())
        parts: list[str] = []
        cursor = 0
        for f in findings:
            start, end = index[f.start], index[f.end - 1] + 1
            if start < cursor:  # overlapping after mapping; extend previous placeholder
                cursor = max(cursor, end)
                continue
            parts.append(text[cursor:start])
            parts.append(placeholder(f.category))
            cursor = end
        parts.append(text[cursor:])
        return RedactionResult(
            "".join(parts), DetectionReport.from_counter(Counter(f.category for f in findings))
        )

    # -------------------------------------------------------------- structures
    def scan_structure(self, obj: object, *, _depth: int = 0) -> DetectionReport:
        """Scan nested mappings/sequences/models, including mapping keys and numeric leaves."""
        report = DetectionReport.empty()
        for text in _iter_scannable(obj):
            report = report.merge(self.detect(text))
        return report

    def redact_structure(self, obj: object) -> tuple[object, DetectionReport]:
        total = DetectionReport.empty()

        def walk(value: object, depth: int) -> object:
            nonlocal total
            if depth > _MAX_DEPTH:
                raise InputTooLargeError(details={"max_depth": _MAX_DEPTH})
            if isinstance(value, str):
                result = self.redact(value)
                total = total.merge(result.report)
                return result.text
            if isinstance(value, Mapping):
                return {walk(k, depth + 1): walk(v, depth + 1) for k, v in value.items()}
            if isinstance(value, list | tuple):
                return type(value)(walk(v, depth + 1) for v in value)
            if hasattr(value, "model_dump"):
                return walk(value.model_dump(mode="json"), depth + 1)
            if isinstance(value, bool) or value is None:
                return value
            if isinstance(value, int | float):
                text = _number_text(value)
                if text is not None and self.contains_sensitive(_NumericLeaf(text)):
                    result = self.redact(text)
                    total = total.merge(result.report)
                    return result.text
                return value
            # Unknown types cannot be checked safely; scanning their str() would be unreliable.
            total = total.merge(DetectionReport.from_counter({PiiCategory.AMBIGUOUS_NUMBER: 1}))
            return "[UNSUPPORTED_VALUE]"

        return walk(obj, 0), total


_MAX_DEPTH = 32


class _NumericLeaf(str):
    """Text form of a numeric structure leaf (see :meth:`PrivacyService.detect`)."""


def _number_text(value: int | float) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        if not value.is_integer() or abs(value) < 1e6:
            return None
        value = int(value)
    return str(value) if abs(value) >= 1000 else None


def _iter_scannable(obj: object, depth: int = 0) -> Iterable[str]:
    if depth > _MAX_DEPTH:
        raise InputTooLargeError(details={"max_depth": _MAX_DEPTH})
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, bytes | bytearray):
        try:
            yield bytes(obj).decode("utf-8")
        except UnicodeDecodeError:
            yield "0" * 20  # undecodable bytes: force an ambiguous finding (fail safe)
    elif isinstance(obj, Mapping):
        for k, v in obj.items():
            yield from _iter_scannable(k, depth + 1)
            yield from _iter_scannable(v, depth + 1)
    elif isinstance(obj, list | tuple | set | frozenset):
        for v in obj:
            yield from _iter_scannable(v, depth + 1)
    elif hasattr(obj, "model_dump"):
        yield from _iter_scannable(obj.model_dump(mode="json"), depth + 1)
    elif isinstance(obj, bool) or obj is None:
        return
    elif isinstance(obj, int | float):
        text = _number_text(obj)
        if text is not None:
            yield _NumericLeaf(text)
    elif isinstance(obj, StrEnum):
        yield str(obj)
    else:
        yield str(obj)


default_service = PrivacyService()
detect = default_service.detect
redact = default_service.redact
contains_sensitive = default_service.contains_sensitive
scan_structure = default_service.scan_structure
redact_structure = default_service.redact_structure
