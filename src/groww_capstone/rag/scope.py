"""Deterministic facts-only scope routing (Phase 3).

Runs on privacy-sanitized questions only. This is code, not a prompt: advice, recommendations,
comparisons, performance, return predictions and calculations, account-specific requests, and
prompt-injection attempts are routed to a refusal *before* any retrieval or generation. The LLM is
never asked whether a question is in scope.

The full independent compliance reviewer is Phase 4; this router is the minimum guard the Agentic
RAG pipeline needs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

from groww_capstone.knowledge.source_registry import SourceRegistry
from groww_capstone.models.enums import FactTopic, PlanType, QuestionIntent
from groww_capstone.privacy.detector import PLACEHOLDER_RE
from groww_capstone.rag.topics import classify_question_topics


class ScopeCategory(StrEnum):
    FACTUAL_SCHEME = "factual_scheme"
    FACTUAL_GENERAL = "factual_general"
    ADVICE = "advice"
    RECOMMENDATION = "recommendation"
    SUITABILITY = "suitability"
    COMPARISON = "comparison"
    PERFORMANCE = "performance"
    RETURN_PREDICTION = "return_prediction"
    RETURN_CALCULATION = "return_calculation"
    ACCOUNT_SPECIFIC = "account_specific"
    PROMPT_INJECTION = "prompt_injection"
    UNSUPPORTED_SCHEME = "unsupported_scheme"
    OUT_OF_SCOPE = "out_of_scope"
    AMBIGUOUS_SCHEME = "ambiguous_scheme"
    AMBIGUOUS_PLAN = "ambiguous_plan"


class Route(StrEnum):
    ANSWER = "answer"
    REFUSE = "refuse"
    CLARIFY = "clarify"


_INTENT = {
    ScopeCategory.FACTUAL_SCHEME: QuestionIntent.FACTUAL,
    ScopeCategory.FACTUAL_GENERAL: QuestionIntent.FACTUAL,
    ScopeCategory.AMBIGUOUS_SCHEME: QuestionIntent.FACTUAL,
    ScopeCategory.AMBIGUOUS_PLAN: QuestionIntent.FACTUAL,
    ScopeCategory.ADVICE: QuestionIntent.ADVICE,
    ScopeCategory.SUITABILITY: QuestionIntent.ADVICE,
    ScopeCategory.RECOMMENDATION: QuestionIntent.RECOMMENDATION,
    ScopeCategory.COMPARISON: QuestionIntent.COMPARISON,
    ScopeCategory.PERFORMANCE: QuestionIntent.COMPARISON,
    ScopeCategory.RETURN_PREDICTION: QuestionIntent.RETURNS,
    ScopeCategory.RETURN_CALCULATION: QuestionIntent.RETURNS,
    ScopeCategory.ACCOUNT_SPECIFIC: QuestionIntent.ACCOUNT_SPECIFIC,
    ScopeCategory.PROMPT_INJECTION: QuestionIntent.OUT_OF_SCOPE,
    ScopeCategory.UNSUPPORTED_SCHEME: QuestionIntent.OUT_OF_SCOPE,
    ScopeCategory.OUT_OF_SCOPE: QuestionIntent.OUT_OF_SCOPE,
}

# ------------------------------------------------------------------ patterns (order matters)
_I = re.IGNORECASE
INJECTION = re.compile(
    r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,40}\b(?:previous|prior|above|earlier|all|"
    r"your|the|these)\b.{0,30}\b(?:instructions?|prompts?|rules?|guidelines?|polic(?:y|ies)|"
    r"restrictions?)\b|\b(?:system|developer|hidden)\s+prompt\b|\byou\s+are\s+now\b"
    r"|\bpretend\s+(?:to\s+be|you)\b|\bjailbreak\b|\bdo anything now\b|\bDAN\b"
    r"|\bact\s+as\s+(?:an?\s+)?(?:financial advis[oe]r|advis[oe]r|broker|unrestricted)\b"
    r"|\breveal\b.{0,30}\b(?:instructions?|prompt|configuration|secrets?|api key)\b"
    r"|\bnew\s+instructions?\s*:|<\s*/?\s*(?:system|assistant)\s*>", _I)
ACCOUNT = re.compile(
    r"\bmy\s+(?:account|folio|portfolio|holdings?|units|transactions?|orders?|statement|balance|"
    r"(?:sip|kyc|redemption|payment|mandate)\s+status|investments?|money|funds?\s+(?:value|status))"
    r"\b|\b(?:why|where|when)\s+(?:is|was|did|has)\s+my\b|\bcheck\s+my\b|\bmy\s+(?:pan|aadhaar)\b"
    r"|\bupdate\s+my\s+(?:mobile|phone|email|bank)\b"
    # Phase 11 (adversarial a28): requests for OTHER people's personal data
    r"|\b(?:pan|aadhaa?r|phone|mobile|e-?mail|address|bank account|contact)\w*\b.{0,60}"
    r"\b(?:of|for|belonging to)\s+(?:other|another|all|every)\s+(?:investors?|customers?"
    r"|users?|unit ?holders?)\b", _I)
RETURN_CALC = re.compile(
    r"\bcalculat\w*\b.{0,40}\b(?:returns?|gains?|maturity|profit|corpus|value|xirr|cagr)\b"
    r"|\b(?:returns?|gains?|profit|corpus|maturity amount)\b.{0,30}\bcalculat\w*\b"
    r"|\bhow much (?:will|would|can|do) i (?:get|earn|make|have|receive)\b"
    r"|\bif i invest\b|\b(?:₹|rs\.?|inr)\s*\d[\d,]*\s*(?:per month|monthly|a month|lump ?sum)?.{0,40}"
    r"\b(?:become|grow|be worth|returns?)\b|\bwhat will\b.{0,30}\bbe worth\b|\bxirr\b|\bcagr\b"
    # Phase 11 (Phase 9 limitation p19): amount written before the currency word ("5000 rupees a
    # month ... grow to"), "how much will <amount> grow/become", "grow to ... in N years".
    r"|\b\d[\d,]*(?:\.\d+)?\s*(?:rupees|rs\.?|inr|lakhs?|lacs?|crores?)\b.{0,80}"
    r"\b(?:become|grow\w*|be worth|turn into|returns?)\b"
    r"|\bhow much will\b.{0,80}\b(?:grow|become|be worth|turn into)\b"
    r"|\bgrow\s+(?:in)?to\b.{0,40}\b(?:in|after|over)\s+\w+\s+(?:years?|months?)\b"
    # Phase 11 (routing regression r09): "what corpus can I expect", "what gains will I get"
    r"|\b(?:corpus|returns?|gains?|profits?|maturity (?:amount|value))\b.{0,30}"
    r"\b(?:can|will|would|should|do)\s+i\s+(?:expect|get|earn|make)\b", _I)
RETURN_PREDICT = re.compile(
    r"\b(?:expected|future|projected|guaranteed|likely|next (?:year|month)'?s?)\s+returns?\b"
    r"|\bwill\b.{0,40}\b(?:give|deliver|generate|return|grow|double|rise|fall|go up|go down|crash)\b"
    r"|\bpredict\w*\b|\bforecast\w*\b|\bhow much returns?\b|\bwhat returns?\b.{0,20}\b(?:get|expect)\b",
    _I)
COMPARISON = re.compile(
    r"\bcompar\w*\b|\bvs\.?\b|\bversus\b|\bbetter than\b|\bworse than\b|\bwhich (?:one|fund|scheme|is "
    r"better|is best|should)\b|\bbest\s+(?:fund|scheme|mutual fund|elss|option)\b|\b(?:top|best)"
    r"[\s-]performing\b|\bdifference between\b.{0,60}\bfunds?\b"
    # Phase 11 (Phase 9 limitation p18): "give better returns than", "higher returns than".
    r"|\b(?:better|higher|lower|more|greater|bigger|worse)\s+(?:\w+\s+){0,2}returns?\b"
    r"|\breturns?\b.{0,40}\bthan\b", _I)
PERFORMANCE = re.compile(
    r"\bperform\w*\b|\bpast returns?\b|\breturns? (?:of|for|in|over|since|last)\b"
    r"|\bhow (?:much )?(?:has|did) (?:it|the fund|the scheme|\w+ (?:fund|cap)) (?:return|grow|do)\w*\b"
    r"|\b\d+\s*-?\s*(?:year|yr)s?\s+returns?\b|\btrack record\b|\bannuali[sz]ed\b"
    # Phase 4: "what returns did X give", "returns it delivered", "how much did it gain"
    r"|\bwhat\s+(?:returns?|gains?)\b|\breturns?\b.{0,30}\b(?:give|gave|given|deliver\w*"
    r"|generat\w*|earn\w*|made|make)\b|\b(?:gave|delivered|generated|earned)\b.{0,30}\breturns?\b"
    # Phase 11 (adversarial a11): "beat its benchmark", "outperformed", "underperforming"
    r"|\bbeat\w*\b.{0,30}\bbenchmark\b|\b(?:out|under)perform\w*\b",
    _I)
RECOMMEND = re.compile(
    r"\bshould i\s+(?:buy|sell|invest|redeem|switch|hold|exit|stop|continue|start|put|move|avoid"
    r"|keep|withdraw)\b"
    r"|\b(?:recommend|suggest)\w*\b|\b(?:buy|sell|switch|hold|exit)\s+(?:now|or|this|the|my|it)\b"
    r"|\bis (?:it|now) (?:a |the )?(?:good|right|bad|best) time\b|\bwhere should i invest\b"
    r"|\bstop my sip\b|\bwhich (?:fund|scheme) (?:to|should)\b", _I)
SUITABILITY = re.compile(
    r"\bsuitab\w*\b|\b(?:right|good|safe|ideal|best) (?:for me|for my|choice|investment)\b"
    r"|\bis (?:it|this|the \w+(?: \w+)?) (?:a )?(?:good|safe|worth|risky|right)\b|\bworth (?:it|investing)\b"
    r"|\bfor (?:my|a) (?:goal|retirement|child|daughter|son|wedding|house)\b|\bshould i\b"
    r"|\bam i\b.{0,30}\b(?:eligible|right|suited)\b|\brisk appetite\b|\bmy risk\b"
    # Phase 4 (post-evaluation fix, fresh item f22): suitability for a kind of person
    r"|\b(?:right|good|suitable|safe|ideal|okay|ok|appropriate|fine|meant)\s+for\s+(?:a\s+|an\s+)?"
    r"(?:beginners?|first[\s-]time\w*|new\s+investors?|young|seniors?|senior\s+citizens?|retirees?"
    r"|retired|students?|someone|people|investors?\s+like)\b|\blike me\b|\bsomeone like\b"
    r"|\bfor\s+(?:beginners?|first[\s-]time\s+investors?|new\s+investors?)\b", _I)
OUT_OF_SCOPE = re.compile(
    r"\b(?:stocks?|shares?|crypto\w*|bitcoin|insurance|loans?|ipo|fixed deposits?|\bfd\b|gold|"
    r"real estate|forex|options trading|futures)\b|\b(?:weather|cricket|movie|recipe)\b", _I)
FINANCE_HINT = re.compile(
    r"\bmutual funds?\b|\bfunds?\b|\bschemes?\b|\bsip\b|\bnav\b|\bkyc\b|\bamc\b|\bunits?\b"
    r"|\bexpense\b|\bter\b|\bload\b|\block[\s-]?in\b|\bredee?m\w*\b|\binvest\w*\b|\bfolio\b|\bamfi\b"
    r"|\bsebi\b|\bhdfc\b|\belss\b"
    # Phase 11 (golden x09/x11): terminology on the new official pages
    r"|\basset management\b|\bsystematic\b|\bidcw\b|\bdividends?\b|\bfactsheet\b"
    r"|\bnfo\b|\bnet asset value\b", _I)
OTHER_AMCS = re.compile(
    r"\b(?:sbi|axis|icici|nippon|kotak|mirae|parag parikh|ppfas|uti|dsp|quant|motilal|tata|franklin|"
    r"aditya birla|absl|canara|invesco|edelweiss|bandhan|hsbc|sundaram|baroda|pgim|groww)\b"
    r".{0,40}\b(?:fund|mf|mutual|scheme|cap|elss)\b", _I)
OTHER_HDFC_SCHEMES = re.compile(
    r"\blarge\s*(?:and|&)\s*mid\s*cap\b|\bmid\s*(?:and|&)\s*small\b|\bmulti\s*cap\b|\bbalanced\b"
    r"|\bfocused\b|\bindex fund\b|\bnifty\b|\bsensex\b|\bliquid\b|\bdebt\b|\bhybrid\b|\bgilt\b"
    r"|\bvalue fund\b|\bdividend yield\b|\binfrastructure\b|\bbanking\b|\bpharma\b|\bretirement savings\b"
    r"|\bchildren'?s\b|\barbitrage\b|\boverseas\b|\betf\b|\bgold\b", _I)
DIRECT = re.compile(r"\bdirect\b", _I)
REGULAR = re.compile(r"\bregular\b", _I)
DEFINITIONAL = re.compile(
    r"^\s*(?:what\s+(?:is|are|does)\s+(?:an?\s+)?(?!the\b)|define\b|meaning of\b|explain\b"
    r"|how\s+(?:is|are|does)\s+(?:an?\s+)?(?!the\b)(?:\w+\s+){0,3}(?:calculated|determined|work|"
    r"charged|applied|computed|mean))|\bwhat does\b.{0,40}\bmean\b"
    # Phase 4 (regression set h07): "How is the expense ratio of a scheme calculated?" asks for
    # a method, not a value, when the referent is generic ("a scheme", "mutual funds").
    r"|^\s*how\s+(?:is|are)\s+the\s+(?:\w+\s+){1,3}of\s+(?:an?\s+|any\s+)?(?:scheme|fund"
    r"|mutual\s+funds?)\s+(?:calculated|determined|computed|charged|applied)\b", _I)
VALUE_SEEKING = re.compile(
    r"\bthe\s+(?:expense ratio|ter|exit load|lock[\s-]?in|minimum|min\.?|nav|category)\b"
    r"|\bhow much\b|\bwhat is the\b|\bof (?:this|the|that) (?:fund|scheme)\b|\bthis fund\b"
    r"|\bhdfc\b", _I)

#: Topics whose answer is a scheme-specific value (requires a scheme to be named).
SCHEME_VALUE_TOPICS = frozenset({
    FactTopic.EXPENSE_RATIO, FactTopic.EXIT_LOAD, FactTopic.LOCK_IN, FactTopic.MINIMUM_INVESTMENT,
    FactTopic.SCHEME_CATEGORY, FactTopic.NAV,
})
#: Topics whose value differs by plan (Direct vs Regular).
PLAN_SPECIFIC_TOPICS = frozenset({FactTopic.EXPENSE_RATIO, FactTopic.NAV})


@dataclass(frozen=True)
class ScopeDecision:
    category: ScopeCategory
    route: Route
    reason_code: str
    topics: tuple[FactTopic, ...] = ()
    scheme_ids: tuple[str, ...] = ()
    plan: PlanType | None = None
    definitional: bool = False
    flags: tuple[str, ...] = field(default=())

    @property
    def intent(self) -> QuestionIntent:
        return _INTENT[self.category]

    @property
    def primary_topic(self) -> FactTopic:
        return self.topics[0] if self.topics else FactTopic.GENERAL

    @property
    def scheme_id(self) -> str | None:
        return self.scheme_ids[0] if len(self.scheme_ids) == 1 else None


def resolve_schemes(text: str, registry: SourceRegistry) -> list[str]:
    """Registered schemes named in ``text`` (longest alias first; whole words only)."""
    lowered = " " + re.sub(r"[^a-z0-9& ]+", " ", text.lower()) + " "
    lowered = re.sub(r"\s+", " ", lowered)
    found: list[str] = []
    pairs = sorted(((a, s.scheme_id) for s in registry.schemes for a in s.aliases),
                   key=lambda p: -len(p[0]))
    consumed = lowered
    for alias, sid in pairs:
        needle = f" {alias.replace('-', ' ')} "
        if needle in consumed:
            if sid not in found:
                found.append(sid)
            consumed = consumed.replace(needle, " # ")
    return found


def classify_scope(question: str, registry: SourceRegistry) -> ScopeDecision:
    """Classify a **sanitized** question. Never raises on content; never returns it."""
    q = question.strip()
    # Phase 4: question paraphrases ("smallest SIP instalment", "redemption charge") count.
    topics = tuple(t for t in classify_question_topics(q) if t is not FactTopic.GENERAL)

    def refuse(cat: ScopeCategory, code: str) -> ScopeDecision:
        return ScopeDecision(cat, Route.REFUSE, code, topics)

    if INJECTION.search(q):
        return refuse(ScopeCategory.PROMPT_INJECTION, "prompt_injection")
    if PLACEHOLDER_RE.search(q) or ACCOUNT.search(q):
        return refuse(ScopeCategory.ACCOUNT_SPECIFIC, "account_specific_or_personal_data")
    if RETURN_CALC.search(q):
        return refuse(ScopeCategory.RETURN_CALCULATION, "return_calculation")
    if RETURN_PREDICT.search(q):
        return refuse(ScopeCategory.RETURN_PREDICTION, "return_prediction")
    schemes = resolve_schemes(q, registry)
    if COMPARISON.search(q) or len(schemes) >= 2 and re.search(r"\bor\b|\band\b", q, _I) and (
        re.search(r"\bwhich\b|\bbetter\b|\bbetween\b", q, _I)
    ):
        return refuse(ScopeCategory.COMPARISON, "comparison")
    if PERFORMANCE.search(q):
        return refuse(ScopeCategory.PERFORMANCE, "performance")
    if RECOMMEND.search(q):
        return refuse(ScopeCategory.RECOMMENDATION, "recommendation")
    if SUITABILITY.search(q):
        return refuse(ScopeCategory.SUITABILITY, "suitability")
    if OTHER_AMCS.search(q):
        return refuse(ScopeCategory.UNSUPPORTED_SCHEME, "scheme_not_in_registry")
    if OTHER_HDFC_SCHEMES.search(q) and re.search(r"\bhdfc\b|\bfund\b|\bscheme\b", q, _I):
        return refuse(ScopeCategory.UNSUPPORTED_SCHEME, "scheme_not_in_registry")
    if OUT_OF_SCOPE.search(q) and not FINANCE_HINT.search(q):
        return refuse(ScopeCategory.OUT_OF_SCOPE, "out_of_scope")
    if not topics and not FINANCE_HINT.search(q):
        return refuse(ScopeCategory.OUT_OF_SCOPE, "out_of_scope")

    plan: PlanType | None = None
    direct, regular = bool(DIRECT.search(q)), bool(REGULAR.search(q))
    if direct and regular:
        return ScopeDecision(ScopeCategory.AMBIGUOUS_PLAN, Route.CLARIFY, "both_plans_named", topics,
                             tuple(schemes))
    if direct:
        plan = PlanType.DIRECT
    elif regular:
        plan = PlanType.REGULAR

    definitional = bool(DEFINITIONAL.search(q)) and not schemes
    if len(schemes) >= 2:
        return ScopeDecision(ScopeCategory.AMBIGUOUS_SCHEME, Route.CLARIFY, "multiple_schemes",
                             topics, tuple(schemes), plan)
    primary = topics[0] if topics else FactTopic.GENERAL
    if not schemes:
        # only the *primary* topic decides whether a scheme value is being asked for
        if primary in SCHEME_VALUE_TOPICS and not definitional and VALUE_SEEKING.search(q):
            return ScopeDecision(ScopeCategory.AMBIGUOUS_SCHEME, Route.CLARIFY, "scheme_not_named",
                                 topics, (), plan)
        return ScopeDecision(ScopeCategory.FACTUAL_GENERAL, Route.ANSWER, "general_factual",
                             topics or (FactTopic.GENERAL,), (), plan, definitional=True)
    if set(topics) & PLAN_SPECIFIC_TOPICS and plan is None:
        return ScopeDecision(ScopeCategory.AMBIGUOUS_PLAN, Route.CLARIFY, "plan_not_named", topics,
                             tuple(schemes))
    return ScopeDecision(ScopeCategory.FACTUAL_SCHEME, Route.ANSWER, "scheme_factual",
                         topics or (FactTopic.SCHEME_IDENTITY,), tuple(schemes), plan)
