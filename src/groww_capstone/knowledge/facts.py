"""Topic classification and numerical fact extraction from extracted official text (Phase 3).

Facts are *located*, never inferred: each one is a value literally present in a source sentence,
kept with its unit, the full sentence (its conditions and qualifiers), the section heading, the
scheme/plan the source belongs to, and an explicitly stated effective date if the sentence has one.

* Illustrative values ("For example: if the NAV is ₹10 …") are marked ``illustrative`` and are not
  answerable facts.
* Bare years, regulation and circular numbers are not numerical facts.
* Nothing here computes, converts, or fills in a value.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date, datetime

from groww_capstone.models.enums import FactTopic

# ------------------------------------------------------------------ topics
TOPIC_PATTERNS: dict[FactTopic, re.Pattern[str]] = {
    FactTopic.EXPENSE_RATIO: re.compile(
        r"(?i)\bexpense ratio\b|\bTER\b|\btotal expense\b|\bbase expense\b|\bBER\b"
        r"|\boperating expenses?\b|\bexpenses? (?:charged|for managing)\b"),
    FactTopic.EXIT_LOAD: re.compile(r"(?i)\bexit[\s-]?loads?\b|\bload structure\b"),
    FactTopic.LOCK_IN: re.compile(r"(?i)\block[\s-]?in\b|\blocked[\s-]?in\b"),
    FactTopic.MINIMUM_INVESTMENT: re.compile(
        r"(?i)\bminimum (?:investment|application|amount|sip|purchase|subscription)\b"
        r"|\bmin(?:imum)?\.? (?:sip|lumpsum|lump sum)\b|\badditional purchase\b"),
    FactTopic.KYC: re.compile(
        r"(?i)\bkyc\b|\bknow your customer\b|\bckyc\b|\bin-person verification\b|\bIPV\b"
        r"|\bproof of (?:identity|address)\b|\bkra\b"),
    FactTopic.REDEMPTION: re.compile(
        r"(?i)\bredemption\b|\bredeem\w*\b|\brepurchase\w*\b|\bcut[\s-]?off\b|\bswitch[\s-]?out\b"),
    FactTopic.NAV: re.compile(r"(?i)\bNAVs?\b|\bnet asset value\b"),
    FactTopic.FEE_DEFINITION: re.compile(
        r"(?i)\bbrokerage\b|\btransaction cost\b|\bstatutory (?:levies|charges)\b|\bGST\b"
        r"|\bstamp duty\b|\bSTT\b|\bcommission\b|\bdistribution expenses?\b|\bentry load\b"),
    FactTopic.SCHEME_CATEGORY: re.compile(
        r"(?i)\bscheme category\b|\bcategory of (?:the )?scheme\b|\b(?:large|mid|small|flexi)[\s-]?cap "
        r"fund\b|\bequity linked savings scheme\b|\bopen[\s-]ended equity scheme\b"),
    FactTopic.PLAN_IDENTITY: re.compile(r"(?i)\bdirect plan\b|\bregular plan\b"),
    FactTopic.SCHEME_RESTRICTION: re.compile(
        r"(?i)\bnot permitted\b|\bcannot be (?:repurchased|redeemed)\b|\brestrict\w*\b"
        r"|\bclosed[\s-]ended\b"),
}


def classify_topics(text: str) -> list[FactTopic]:
    topics = [t for t, rx in TOPIC_PATTERNS.items() if rx.search(text)]
    return topics or [FactTopic.GENERAL]


# ------------------------------------------------------------------ numerical facts
_WORD_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                 "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "thirty": 30}
_NUM = r"\d+(?:,\d{2,3})*(?:\.\d+)?"
_FACT_RE = re.compile(
    rf"(?P<pct>{_NUM})\s*(?P<pct_unit>%|percent\b|per cent\b)"
    rf"|(?P<bps>{_NUM})\s*(?P<bps_unit>bps\b|basis points?\b)"
    rf"|(?P<cur>₹|\bRs\.?|\bINR)\s*(?P<amt>{_NUM})\s*(?P<scale>lakhs?|crores?|cr\b)?"
    rf"|\b(?P<dur>{_NUM}|{'|'.join(_WORD_NUMBERS)})\s*-?\s*(?P<dur_unit>years?|months?|days?|business days?)\b",
    re.IGNORECASE,
)
_MONTHS = ("january february march april may june july august september october november "
           "december").split()
_DATE_RES = (
    (re.compile(r"(?i)\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2}),\s*(\d{4})\b"), "mdy"),
    (re.compile(r"(?i)\b(\d{1,2})\s+(" + "|".join(_MONTHS) + r"),?\s+(\d{4})\b"), "dmy"),
    (re.compile(r"(?i)\b(\d{1,2})-(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)-(\d{4})\b"),
     "dmy_short"),
)
_EFFECTIVE_RE = re.compile(r"(?i)\beffective\s+(?:from|on|date)\b|\bw\.?e\.?f\.?\b|\bwith effect from\b")
_ILLUSTRATIVE_RE = re.compile(r"(?i)\bfor example\b|\be\.g\.|\bfor instance\b|\billustrat\w+\b"
                              r"|\bsuppose\b|\bhypothetical\b")
_CONDITION_RE = re.compile(
    r"(?i)\b(?:if|unless|provided|subject to|within|after|before|up to|upto|at least|whichever"
    r"|except|other than|only|not|in respect of|beyond|for (?:units|redemptions|investments))\b"
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z(‘'\"“])")
# Public names for other modules (the underscore names are kept for internal use).
FACT_RE = _FACT_RE
CONDITION_RE = _CONDITION_RE
ILLUSTRATIVE_RE = _ILLUSTRATIVE_RE


def parse_date(text: str) -> date | None:
    """First explicit calendar date in ``text`` (never inferred)."""
    for rx, form in _DATE_RES:
        m = rx.search(text)
        if not m:
            continue
        try:
            if form == "mdy":
                return date(int(m.group(3)), _MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)))
            if form == "dmy":
                return date(int(m.group(3)), _MONTHS.index(m.group(2).lower()) + 1, int(m.group(1)))
            return datetime.strptime(f"{m.group(1)}-{m.group(2)}-{m.group(3)}", "%d-%b-%Y").date()
        except ValueError:
            return None
    return None


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Character spans of sentences in ``text``."""
    spans, start = [], 0
    for m in _SENTENCE_SPLIT.finditer(text):
        spans.append((start, m.start()))
        start = m.end()
    spans.append((start, len(text)))
    return [(s, e) for s, e in spans if text[s:e].strip()]


@dataclass(frozen=True)
class NumericFact:
    topic: str
    value: str  # literal text of the number as written in the source
    unit: str
    excerpt: str  # the whole sentence: conditions and qualifiers stay attached
    section: str
    scheme_id: str | None
    plan_type: str
    effective_date: str | None  # ISO date, only when the sentence states one
    illustrative: bool
    has_conditions: bool
    start: int  # offsets of the excerpt in the snapshot's canonical text
    end: int

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _unit(m: re.Match[str]) -> tuple[str, str]:
    if m.group("pct"):
        return m.group("pct"), "percent"
    if m.group("bps"):
        return m.group("bps"), "basis_points"
    if m.group("amt"):
        scale = (m.group("scale") or "").lower().rstrip("s")
        return m.group("amt"), "inr" + (f"_{scale}" if scale else "")
    unit = m.group("dur_unit").lower()
    unit = "business_days" if unit.startswith("business") else unit.rstrip("s") + "s"
    return m.group("dur"), unit


def extract_numeric_facts(
    text: str, *, offset: int, section: str, scheme_id: str | None, plan_type: str,
) -> list[NumericFact]:
    facts: list[NumericFact] = []
    for s, e in split_sentences(text):
        sentence = text[s:e].strip()
        matches = list(_FACT_RE.finditer(sentence))
        if not matches:
            continue
        topics = classify_topics(sentence + " " + section)
        effective = parse_date(sentence) if _EFFECTIVE_RE.search(sentence) else None
        for m in matches:
            value, unit = _unit(m)
            facts.append(NumericFact(
                topic=topics[0].value, value=value, unit=unit, excerpt=sentence, section=section,
                scheme_id=scheme_id, plan_type=plan_type,
                effective_date=effective.isoformat() if effective else None,
                illustrative=bool(_ILLUSTRATIVE_RE.search(sentence)),
                has_conditions=bool(_CONDITION_RE.search(sentence)),
                start=offset + s, end=offset + e,
            ))
    return facts


_BARE_VALUE = re.compile(r"^(?P<label>[^:]{2,60}):\s*(?P<value>\d+(?:[.,]\d+)*)\s*$")


def extract_field_fact(
    text: str, *, offset: int, section: str, scheme_id: str | None, plan_type: str,
) -> NumericFact | None:
    """A label/value field whose value is a bare number. Its unit is NOT stated on the page and is
    recorded as ``unstated`` — it is never guessed."""
    m = _BARE_VALUE.match(text)
    if not m:
        return None
    topics = classify_topics(m.group("label") + " " + section)
    return NumericFact(
        topic=topics[0].value, value=m.group("value"), unit="unstated", excerpt=text,
        section=section, scheme_id=scheme_id, plan_type=plan_type, effective_date=None,
        illustrative=False, has_conditions=False, start=offset, end=offset + len(text),
    )


def stated_source_date(texts: list[str]) -> date | None:
    """A page-level 'last updated / as on' date, only if the page states one explicitly."""
    rx = re.compile(r"(?i)\b(?:last updated|updated on|as on|as of|effective date)\s*:?\s*(.{6,30})")
    for text in texts:
        m = rx.search(text)
        if m:
            found = parse_date(m.group(1))
            if found:
                return found
    return None
