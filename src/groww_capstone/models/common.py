"""Shared model building blocks: base model, safe text, IDs, hashes, UTC datetimes, text rules."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, StringConstraints

from groww_capstone.privacy.detector import default_service
from groww_capstone.timeutils import ensure_utc


class CapstoneModel(BaseModel):
    """Base: unknown fields forbidden, inputs never echoed in validation errors."""

    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        validate_assignment=True,
        str_strip_whitespace=False,
        use_enum_values=False,
    )


def _reject_sensitive(value: str) -> str:
    report = default_service.detect(value)
    if report.has_findings:
        cats = ",".join(c.value for c in report.categories)
        raise ValueError(f"text contains sensitive identifiers (categories: {cats})")
    return value


#: Free text that must not contain any detectable sensitive identifier. Placeholders such as
#: ``[PAN]`` are allowed. This makes every model construction a privacy boundary.
SafeText = Annotated[str, AfterValidator(_reject_sensitive)]

# ------------------------------------------------------------------ identifiers
_LETTERS = "abcdefghijklmnopqrstuvwxyz"


def _letters(number: int) -> str:
    """Encode an integer with letters only, so IDs never look like numeric identifiers."""
    out = []
    while number:
        number, rem = divmod(number, 26)
        out.append(_LETTERS[rem])
    return "".join(reversed(out)) or "a"


ID_PATTERN = r"^[a-z]{2,8}_[a-z]{8,64}$"
Identifier = Annotated[str, StringConstraints(pattern=ID_PATTERN)]


def new_id(prefix: str) -> str:
    return f"{prefix}_{_letters(uuid.uuid4().int)}"


def stable_id(prefix: str, *parts: str) -> str:
    """Deterministic ID from non-sensitive parts (e.g. dataset + external review ID)."""
    name = "\x1f".join(parts)
    return f"{prefix}_{_letters(uuid.uuid5(uuid.NAMESPACE_URL, name).int)}"


def digest_id(prefix: str, digest_hex: str) -> str:
    return f"{prefix}_{_letters(int(digest_hex, 16))[:60]}"


Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
SafeToken = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.\-]{0,63}$")]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _to_utc(value: datetime) -> datetime:
    return ensure_utc(value)


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]

# ------------------------------------------------------------------ text rules
# Deliberately short: an unknown abbreviation over-counts sentences, which is the safe direction
# for a "≤ 3 sentences" rule.
_ABBREVIATIONS = (
    "e.g.", "i.e.", "etc.", "vs.", "rs.", "mr.", "mrs.", "ms.", "dr.", "approx.", "p.a.", "ltd.",
    "a.m.", "p.m.",  # Phase 3: cut-off times in official redemption text ("3 p.m. on")
)
_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)


def find_urls(text: str) -> list[str]:
    return [u.rstrip(".,;:!?)") for u in _URL_RE.findall(text)]


def count_sentences(text: str) -> int:
    """Conservative sentence count: terminators followed by whitespace/end, ignoring decimals,
    URLs, and common abbreviations (``Rs.``, ``e.g.``)."""
    masked = _URL_RE.sub("URL", text)
    lowered = masked.lower()
    for abbr in _ABBREVIATIONS:
        lowered = re.sub(rf"(?<![a-z]){re.escape(abbr)}", abbr.replace(".", "_"), lowered)
    parts = [p for p in re.split(r"(?<=[.!?])[\"')\]]*\s+", lowered.strip()) if p.strip()]
    return len(parts)


def count_words(text: str) -> int:
    return sum(1 for tok in text.split() if any(ch.isalnum() for ch in tok))
