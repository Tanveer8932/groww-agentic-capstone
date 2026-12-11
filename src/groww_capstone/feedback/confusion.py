"""Recurring product or fee confusion (Phase 5).

A confusion is a *repeated misunderstanding or unclear product behaviour* reported in the selected
week's reviews. Detection is deterministic: a review counts for a category only when a topic term
and a confusion cue occur **in the same sentence** ("the deductions … were not clear"), so a review
that merely mentions brokerage is not counted. A category is *recurring* when at least
:data:`MIN_CONFUSION_REVIEWS` distinct eligible reviews show it.

What this module never does:

* treat a review's claim as fact — "they charge a fee on withdrawal" proves only that a user said
  so. Descriptions are code-owned, say "user-reported", and never assert that Groww confirmed a
  defect or that a fee exists;
* use reviews as a source of financial facts — reviews establish that confusion exists; only
  registered, verified official documents may explain it (see :mod:`.explainer`).

Each confusion records its factual topic (or ``None`` when no registered official source family
covers it, e.g. equity brokerage or trading-account withdrawals) and the candidate official
sources: registered, verified, **non-scheme** educational sources whose indexed chunks are tagged
with that topic.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from groww_capstone.feedback.themes import ClusteringResult
from groww_capstone.knowledge.facts import split_sentences
from groww_capstone.models.common import stable_id
from groww_capstone.models.domain import ReviewRecord
from groww_capstone.models.enums import FactTopic

MIN_CONFUSION_REVIEWS = 2
_I = re.IGNORECASE

_UNCLEAR = (r"\bunclear\b|\bnot\s+(?:always\s+|very\s+)?(?:clear|easy\s+to\s+understand)\b"
            r"|\bwere\s+not\s+clear\b|\bconfus\w*\b|\bdon'?t\s+understand\b"
            r"|\bdidn'?t\s+(?:show|tell|mention|inform|explain)\b|\bnot\s+shown\b|\bhidden\b"
            r"|\btransparen\w*\b|\bnot\s+informed\b|\bno\s+clarity\b|\bwithout\s+(?:any\s+)?notice\b")


@dataclass(frozen=True)
class ConfusionCategory:
    key: str
    description: str  # code-owned, safe, normalized
    topic_rx: re.Pattern[str]
    cue_rx: re.Pattern[str]
    factual_topic: FactTopic | None
    no_topic_reason: str | None = None


CATEGORIES: tuple[ConfusionCategory, ...] = (
    ConfusionCategory(
        "mf_expense_ratio",
        "Users report confusion about mutual fund expense ratios or fund management charges "
        "(user-reported; not independently verified).",
        re.compile(r"\bexpense\s+ratio\b|\bter\b|\bfund\s+management\s+(?:charges?|fees?)\b", _I),
        re.compile(_UNCLEAR + r"|\bwhy\b|\bwhat\s+is\b|\bhow\s+much\b", _I),
        FactTopic.EXPENSE_RATIO),
    ConfusionCategory(
        "mf_exit_load",
        "Users report confusion about exit loads or charges on mutual fund redemption "
        "(user-reported; not independently verified).",
        re.compile(r"\bexit\s+load\b|\bredemption\s+(?:charges?|fees?)\b|\bredeem\w*\b", _I),
        re.compile(_UNCLEAR + r"|\bwhy\b|\bcharged\b|\bdeduct\w*\b", _I),
        FactTopic.EXIT_LOAD),
    ConfusionCategory(
        "kyc_documents",
        "Users report confusion about KYC or identity-document requirements and re-submission "
        "(user-reported; not independently verified).",
        re.compile(r"\bkyc\b|\bpan\s+card\b|\bdocuments?\b|\bre-?verif\w*\b", _I),
        re.compile(_UNCLEAR + r"|\bwhy\s+do\s+we\b|\bagain\b|\bseparate\s+form\b|\bresubmit\w*\b"
                   r"|\bunnecessar\w*\b|\blengthy\b", _I),
        FactTopic.KYC),
    ConfusionCategory(
        "trading_charges_unclear",
        "Users report that brokerage, charges, interest or post-trade deductions were unclear "
        "(user-reported; not independently verified).",
        re.compile(r"\bcharges?\b|\bdeduct\w*\b|\bfees?\b|\bbrokerage\b|\binterest\b|\btaxes\b", _I),
        re.compile(_UNCLEAR, _I),
        None, "no_registered_source_for_trading_charges"),
    ConfusionCategory(
        "withdrawal_availability",
        "Users report confusion about when or whether money can be withdrawn from the trading "
        "account (user-reported; not independently verified).",
        re.compile(r"\bwithdraw\w*\b|\bdraw\s+(?:our\s+)?money\b", _I),
        re.compile(_UNCLEAR + r"|\bdelay\w*\b|\b(?:not|don'?t|didn'?t)\s+allow\w*\b|\bcan'?t\b"
                   r"|\bcannot\b|\bunable\b|\bafter\s+\d|\bsaturdays?\b", _I),
        None, "no_registered_source_for_trading_withdrawals"),
    ConfusionCategory(
        "payment_status",
        "Users report payments shown as failed while money appears blocked or deducted "
        "(user-reported; not independently verified).",
        re.compile(r"\bpayments?\b|\bupi\b|\bnet\s+banking\b", _I),
        re.compile(_UNCLEAR + r"|\bfail\w*\b|\bblocked\b|\bdeducted\b|\bpending\b|\bstatus\b", _I),
        None, "no_registered_source_for_payment_status"),
    ConfusionCategory(
        "account_verification",
        "Users report accounts blocked or stuck in verification without a clear reason "
        "(user-reported; not independently verified).",
        re.compile(r"\baccount\b", _I),
        re.compile(r"\bblocked\b|\blocked\b|\bverification\b|\bno\s+response\b", _I),
        None, "account_specific_not_explainable"),
)
_ORDER = {c.key: i for i, c in enumerate(CATEGORIES)}

_ALLEGATION = re.compile(r"\bfraud\w*\b|\bfake\b|\bscam\w*\b|\bsteal\w*\b|\bmanipulat\w*\b"
                         r"|\bcheat\w*\b", _I)
_FEEDBACK = re.compile(r"\bplease\b|\bkindly\b|\bfeature\b|\bshould\b|\badd\b|\bfix\b|\bimprove\b",
                       _I)


class ReviewKind:
    ALLEGATION = "allegation"
    FACTUAL_QUESTION = "factual_question"
    PRODUCT_FEEDBACK = "product_feedback"
    USER_EXPERIENCE = "user_experience"


def classify_kind(text: str) -> str:
    """Kind of statement, so an allegation is never presented as a verified fact."""
    if _ALLEGATION.search(text):
        return ReviewKind.ALLEGATION
    if "?" in text and re.search(r"\b(?:what|why|how|which|when)\b", text, _I):
        return ReviewKind.FACTUAL_QUESTION
    if _FEEDBACK.search(text):
        return ReviewKind.PRODUCT_FEEDBACK
    return ReviewKind.USER_EXPERIENCE


@dataclass(frozen=True)
class Confusion:
    confusion_id: str
    category: str
    description: str
    review_ids: tuple[str, ...]
    theme_ids: tuple[str, ...]
    kinds: dict[str, int]
    factual_topic: FactTopic | None
    candidate_source_ids: tuple[str, ...]
    evidence_sufficient: bool
    reason_code: str | None = None

    @property
    def review_count(self) -> int:
        return len(self.review_ids)


@dataclass
class ConfusionAnalysis:
    recurring: list[Confusion]
    single_mentions: dict[str, int] = field(default_factory=dict)
    selected: Confusion | None = None


def _sentence_match(text: str, cat: ConfusionCategory) -> bool:
    for s, e in split_sentences(text) or [(0, len(text))]:
        sentence = text[s:e]
        if cat.topic_rx.search(sentence) and cat.cue_rx.search(sentence):
            return True
    return False


def analyse(run_id: str, reviews: Sequence[ReviewRecord], clustering: ClusteringResult,
            topic_sources: dict[FactTopic, tuple[str, ...]]) -> ConfusionAnalysis:
    """``topic_sources``: verified non-scheme official sources per factual topic (from the index)."""
    hits: dict[str, list[ReviewRecord]] = {}
    for r in reviews:
        for cat in CATEGORIES:
            if _sentence_match(r.text, cat):
                hits.setdefault(cat.key, []).append(r)
    recurring: list[Confusion] = []
    singles: dict[str, int] = {}
    for cat in CATEGORIES:
        members = sorted(hits.get(cat.key, []), key=lambda r: r.review_id)
        if len(members) < MIN_CONFUSION_REVIEWS:
            if members:
                singles[cat.key] = len(members)
            continue
        theme_ids = sorted({t.theme_id for r in members
                            if (t := clustering.theme_of(r.review_id)) is not None})
        kinds: dict[str, int] = {}
        for r in members:
            k = classify_kind(r.text)
            kinds[k] = kinds.get(k, 0) + 1
        sources = topic_sources.get(cat.factual_topic, ()) if cat.factual_topic else ()
        reason = cat.no_topic_reason
        if cat.factual_topic is not None and len(sources) < 2:
            reason = "fewer_than_two_verified_official_sources"
        recurring.append(Confusion(
            confusion_id=stable_id("cnf", run_id, cat.key), category=cat.key,
            description=cat.description, review_ids=tuple(r.review_id for r in members),
            theme_ids=tuple(theme_ids), kinds=dict(sorted(kinds.items())),
            factual_topic=cat.factual_topic, candidate_source_ids=tuple(sources),
            evidence_sufficient=cat.factual_topic is not None and len(sources) >= 2,
            reason_code=None if (cat.factual_topic is not None and len(sources) >= 2) else reason,
        ))
    recurring.sort(key=lambda c: (-c.review_count, _ORDER[c.category]))
    # The explainer topic is chosen by review evidence (most-reported recurring confusion), not by
    # how easy it is to answer: an unanswerable top confusion yields a blocked explainer.
    return ConfusionAnalysis(recurring, singles, recurring[0] if recurring else None)
