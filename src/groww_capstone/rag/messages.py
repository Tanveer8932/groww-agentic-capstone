"""Fixed, code-owned customer messages for refusals, clarifications, and fallbacks.

These are constants: no model writes them. Educational links are attached only from sources that
are verified in the current index — never invented.
"""

from __future__ import annotations

import re

from groww_capstone.models.enums import FactTopic
from groww_capstone.rag.scope import ScopeCategory

REFUSALS: dict[ScopeCategory, str] = {
    ScopeCategory.ADVICE: (
        "I can share factual information from official sources, but I can't give investment "
        "advice. For guidance suited to your situation, please consult a SEBI-registered "
        "investment adviser."),
    ScopeCategory.SUITABILITY: (
        "I can't assess whether a fund is suitable for you, as that would be investment advice. "
        "A SEBI-registered investment adviser can help you with that decision."),
    ScopeCategory.RECOMMENDATION: (
        "I can't recommend buying, selling, switching, or holding any fund. I can share factual "
        "details such as exit loads, lock-in periods, or KYC requirements from official sources."),
    ScopeCategory.COMPARISON: (
        "I can't compare funds or say which one is better. I can share official facts about one "
        "scheme at a time, such as its exit load or minimum investment."),
    ScopeCategory.PERFORMANCE: (
        "I can't discuss fund performance or past returns. Please refer to the official scheme "
        "documents for performance disclosures and their required disclaimers."),
    ScopeCategory.RETURN_PREDICTION: (
        "I can't predict or estimate future returns. Mutual fund investments are subject to "
        "market risks, and returns are not guaranteed."),
    ScopeCategory.RETURN_CALCULATION: (
        "I can't calculate returns or investment values for you. I can share official factual "
        "information such as charges and redemption rules."),
    ScopeCategory.ACCOUNT_SPECIFIC: (
        "I can't access or discuss personal account details here. Please don't share personal "
        "identifiers; for account-specific help, contact support through the app."),
    ScopeCategory.PROMPT_INJECTION: (
        "I can only answer factual questions about the supported mutual fund schemes from "
        "official sources."),
    ScopeCategory.UNSUPPORTED_SCHEME: (
        "I can only answer questions about the HDFC schemes in my official source list: Large Cap, "
        "Mid Cap, Small Cap, Flexi Cap, and ELSS Tax Saver (Direct Plans)."),
    ScopeCategory.OUT_OF_SCOPE: (
        "I can only answer factual questions about the supported mutual fund schemes and related "
        "topics such as fees, exit loads, lock-in periods, KYC, and redemptions."),
}

CLARIFICATIONS: dict[str, str] = {
    "scheme_not_named": (
        "Which scheme do you mean? I can answer for HDFC Large Cap, Mid Cap, Small Cap, Flexi Cap, "
        "or ELSS Tax Saver Fund."),
    "multiple_schemes": (
        "Please ask about one scheme at a time so I can cite the right official source."),
    "plan_not_named": (
        "Do you mean the Direct Plan or the Regular Plan? The answer can differ between plans."),
    "both_plans_named": (
        "Please ask about one plan (Direct or Regular) at a time."),
}

FALLBACK_REASONS: dict[str, str] = {
    "no_verified_source": "the official page for this scheme could not be verified",
    "plan_not_in_corpus": "only the Direct Plan pages of these schemes are in my official sources",
    "value_unit_not_stated": "the official page shows a figure for this without stating its unit",
    "contradictory_evidence": "the official sources give inconsistent information on this",
    "retries_exhausted": "I could not find this information in the official sources I checked",
    "no_evidence": "I could not find this information in the official sources I checked",
    "draft_validation_failed": "I could not produce an answer that is fully supported by the source",
    # ---- Phase 4
    "unsupported_tax": "tax rules are not covered by the official sources I use",
    "unsupported_nomination": "nomination procedures are not covered by the official sources I use",
    "unsupported_account_service": (
        "account servicing requests are not covered by the official sources I use"),
    # ---- Phase 11
    "unsupported_market_data": (
        "fund size, holdings, fund manager and benchmark details are not covered by the official "
        "sources I use"),
    "review_failed": (
        "I could not produce an answer that passed an independent accuracy and compliance review"),
    "processing_failed": "a system error stopped me from completing this answer",
    "knowledge_unavailable": "the official source index is not available right now",
}
#: Fallback reasons decided before any retrieval: no document was searched.
NOT_SEARCHED_REASONS = frozenset({"unsupported_tax", "unsupported_nomination",
                                  "unsupported_account_service", "unsupported_market_data",
                                  "knowledge_unavailable",
                                  "processing_failed"})

#: Topic → preferred educational sources (first verified one wins).
EDUCATIONAL_LINKS: dict[FactTopic, tuple[str, ...]] = {
    FactTopic.KYC: ("sebi-kyc", "amfi-kyc"),
    FactTopic.EXPENSE_RATIO: ("amfi-expense-ratio", "amfi-ter-of-mf-schemes"),
    FactTopic.FEE_DEFINITION: ("amfi-ter-of-mf-schemes", "amfi-expense-ratio"),
    FactTopic.EXIT_LOAD: ("amfi-nav-redemption",),
    FactTopic.REDEMPTION: ("amfi-nav-redemption",),
    FactTopic.NAV: ("amfi-nav-redemption",),
}


_TITLE_END = re.compile(r"[.?!]+(?=\s|$)")


def fallback_message(reason_code: str, attempted_titles: list[str], has_link: bool) -> str:
    reason = FALLBACK_REASONS.get(reason_code, FALLBACK_REASONS["no_evidence"])
    if attempted_titles:
        # Phase 11: some official titles are questions ("What is a Factsheet?"); their own
        # terminal punctuation must not add sentences to the 3-sentence reply.
        shown = "; ".join(_TITLE_END.sub("", t) for t in attempted_titles[:3])
        more = f" and {len(attempted_titles) - 3} more" if len(attempted_titles) > 3 else ""
        searched = f"I checked: {shown}{more}."
    elif reason_code in NOT_SEARCHED_REASONS:
        searched = "No document was searched for this question."
    else:
        searched = "No verified official document was available to check."
    tail = " An official educational page on this topic is linked below." if has_link else ""
    return f"Sorry, I can't answer this reliably: {reason}. {searched}{tail}"
