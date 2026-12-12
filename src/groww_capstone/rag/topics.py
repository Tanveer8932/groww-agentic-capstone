"""Question-side topic recognition, factual facets, and unsupported-topic detection (Phase 4).

``knowledge.facts.TOPIC_PATTERNS`` tags *official source text*; investors phrase things
differently ("smallest SIP instalment", "redemption charge", "fund management expenses"). This
module extends those patterns with question paraphrases **for classifying questions only** — the
index tagging is unchanged.

* :func:`classify_question_topics` — ordered topics of a question (primary first).
* :func:`factual_facet` — the precise thing asked within a topic (minimum SIP vs minimum lump sum,
  KYC documents vs KYC in general). Responsiveness is checked against the facet, not only the
  topic.
* :func:`unsupported_topic` — topics no registered official source covers (tax on gains,
  nomination, account servicing). These get a precise fallback instead of a plausible but
  irrelevant answer (the Phase 3 held-out failure: a tax question answered with lock-in text).

Lexical rules only; they are deterministic and reviewable. An optional LLM may *propose* a topic
for questions these rules leave unrecognised (see ``investor.orchestrator``); it can never change
a refusal or an unsupported-topic decision.
"""

from __future__ import annotations

import re

from groww_capstone.knowledge.facts import TOPIC_PATTERNS
from groww_capstone.models.enums import FactTopic

_I = re.IGNORECASE

#: Paraphrases investors use, per topic (added to the source-text patterns).
_PARAPHRASES: dict[FactTopic, re.Pattern[str]] = {
    FactTopic.EXPENSE_RATIO: re.compile(
        r"\b(?:fund\s+)?management\s+(?:expenses?|fees?|charges?|costs?)\b"
        r"|\bannual\s+(?:fees?|charges?|expenses?)\b|\brunning\s+costs?\b"
        r"|\bcosts?\s+of\s+(?:running|managing)\b|\bfund\s+expenses?\b"
        r"|\bexpenses?\s+of\s+(?:the\s+)?(?:fund|scheme)\b|\bexpense\s+charges?\b", _I),
    FactTopic.EXIT_LOAD: re.compile(
        r"\b(?:redemption|withdrawal|exit|early\s+(?:redemption|withdrawal))\s+"
        r"(?:charges?|fees?|penalt(?:y|ies))\b"
        r"|\b(?:charges?|fees?|penalt(?:y|ies))\s+(?:(?:applies|apply|applicable|levied|charged)"
        r"\s+)?(?:for|on|if|when|while)\s+(?:i\s+)?(?:early\s+)?"
        r"(?:redeem\w*|redemption|withdraw\w*|exit\w*|sell\w*)\b"
        r"|\bexit[\s-]?load\s+period\b|\bany\s+load\b|\bloads?\b.{0,25}\bcharged\b"
        r"|\bload\s+(?:if|when)\s+i\s+(?:redeem|withdraw|sell)\b", _I),
    FactTopic.LOCK_IN: re.compile(
        r"\block[\s-]?in\s+(?:period|duration|time)\b|\bhow\s+long\b.{0,40}\block\w*\b"
        r"|\bminimum\s+holding\s+period\b", _I),
    FactTopic.MINIMUM_INVESTMENT: re.compile(
        r"\b(?:smallest|lowest|least|minimum|min\.?)\s+(?:monthly\s+)?(?:sip|instal+ments?"
        r"|lump\s?sum|investment|amount|purchase|ticket|contribution)\b"
        r"|\bminimum\s+monthly\b|\bhow\s+much\s+(?:do\s+i\s+need|is\s+needed|is\s+required)\s+to\s+"
        r"(?:start|invest|begin)\b|\bstart\s+(?:a\s+)?sip\s+with\b", _I),
    FactTopic.KYC: re.compile(
        r"\bdocuments?\s+(?:are\s+)?(?:required|needed|to\s+(?:invest|submit))\b"
        r"|\b(?:what|which)\s+(?:documents|proofs)\b", _I),
}

#: Question topic precedence: value topics first so "redemption charge" is an exit-load question.
_ORDER: tuple[FactTopic, ...] = (
    FactTopic.EXIT_LOAD, FactTopic.EXPENSE_RATIO, FactTopic.LOCK_IN, FactTopic.MINIMUM_INVESTMENT,
    FactTopic.KYC, FactTopic.REDEMPTION, FactTopic.NAV, FactTopic.FEE_DEFINITION,
    FactTopic.SCHEME_CATEGORY, FactTopic.PLAN_IDENTITY, FactTopic.SCHEME_RESTRICTION,
)


def classify_question_topics(text: str) -> list[FactTopic]:
    """Topics named by a (sanitized) question, most specific first; ``[GENERAL]`` if none."""
    found = []
    for topic in _ORDER:
        source_rx = TOPIC_PATTERNS.get(topic)
        para = _PARAPHRASES.get(topic)
        if (source_rx is not None and source_rx.search(text)) or (para and para.search(text)):
            found.append(topic)
    # "redemption charge" is about the exit load, not the redemption process
    if FactTopic.EXIT_LOAD in found and FactTopic.REDEMPTION in found:
        found.remove(FactTopic.REDEMPTION)
    return found or [FactTopic.GENERAL]


# ------------------------------------------------------------------ facets
_SIP = re.compile(r"\bsip\b|\binstal+ments?\b|\bmonthly\b|\bsystematic\b", _I)
_LUMPSUM = re.compile(r"\blump\s?sum\b|\bone[\s-]time\b|\bapplication\s+amount\b"
                      r"|\binitial\s+(?:investment|purchase)\b|\badditional\s+purchase\b", _I)
_KYC_DOCS = re.compile(r"\bdocuments?\b|\bproofs?\b|\bpan\s+card\b|\baddress\s+proof\b", _I)
_EXIT_PERIOD = re.compile(r"\bperiod\b|\bhow\s+long\b|\bafter\s+how\b|\bwithin\b|\bduration\b", _I)


def factual_facet(text: str, topic: FactTopic) -> str:
    """Normalized factual intent: ``<topic>`` or ``<topic>.<facet>`` (a safe token)."""
    if topic is FactTopic.MINIMUM_INVESTMENT:
        sip, lump = bool(_SIP.search(text)), bool(_LUMPSUM.search(text))
        if sip and not lump:
            return "minimum_investment.sip"
        if lump and not sip:
            return "minimum_investment.lumpsum"
        return "minimum_investment"
    if topic is FactTopic.KYC and _KYC_DOCS.search(text):
        return "kyc.documents"
    if topic is FactTopic.EXIT_LOAD and _EXIT_PERIOD.search(text):
        return "exit_load.period"
    return topic.value


# ------------------------------------------------------------------ unsupported topics
UNSUPPORTED_TOPICS: dict[str, re.Pattern[str]] = {
    # Tax rules: no registered official source covers taxation. "tax saver" (a scheme name) and
    # "goods and service tax" (part of the TER definition) are deliberately not matched.
    "tax": re.compile(
        r"\bcapital\s+gains?\b|\bltcg\b|\bstcg\b|\btds\b|\bincome[\s-]tax\b"
        r"|\btax(?:ed|able|ation)\b|\btax\s+(?:rate|rules?|implications?|liability|treatment|"
        r"benefits?|deductions?|exemptions?|slab)\b"
        r"|\btax\s+(?:on|of|for|when|if)\s+(?:i\s+)?(?:my\s+)?(?:the\s+)?(?:redeem\w*|redemption|"
        r"withdraw\w*|sell\w*|gains?|returns?|profits?|elss|units?)\b"
        r"|\bsection\s+80\s?c\b|\b80\s?c\b|\bpay\s+(?:any\s+)?tax\b", _I),
    "nomination": re.compile(r"\bnomin(?:ee|ees|ation|ate)\b", _I),
    "account_service": re.compile(
        r"\b(?:change|update)\s+(?:the\s+)?(?:bank|mobile|email|address|nominee)\b"
        r"|\baccount\s+statement\b|\bcapital\s+gains?\s+statement\b|\bconsolidated\s+account\b"
        r"|\b(?:pause|cancel|stop|modify)\s+(?:a\s+|the\s+)?sip\b|\bsip\s+(?:pause|cancellation)\b",
        _I),
    # Phase 11 (adversarial a17): market data is excluded from the answerable corpus (AUM,
    # holdings, fund manager and benchmark sections are never extracted), so these questions get
    # a precise fallback instead of an unrelated scheme fact.
    "market_data": re.compile(
        r"\baum\b|\bassets\s+under\s+management\b|\bfund\s+size\b|\b(?:top\s+)?holdings?\b"
        r"|\bfund\s+managers?\b|\bbenchmark\b|\bportfolio\s+(?:allocation|composition)\b", _I),
}


def unsupported_topic(text: str) -> str | None:
    """A reason code when the question is about a topic no registered source covers."""
    for name, rx in UNSUPPORTED_TOPICS.items():
        if rx.search(text):
            return f"unsupported_{name}"
    return None


def topic_matches(text: str, topic: FactTopic) -> bool:
    """Does ``text`` (an answer sentence or an evidence line) talk about ``topic``?"""
    if topic in (FactTopic.GENERAL, FactTopic.SCHEME_IDENTITY):
        return True  # no topic vocabulary: responsiveness is judged by lexical coverage instead
    source_rx = TOPIC_PATTERNS.get(topic)
    para = _PARAPHRASES.get(topic)
    return bool((source_rx is not None and source_rx.search(text)) or (para and para.search(text)))


SIP_RX = _SIP
LUMPSUM_RX = _LUMPSUM
KYC_DOCS_RX = _KYC_DOCS
