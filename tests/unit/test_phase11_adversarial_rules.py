"""Phase 11: minimal deterministic fixes for gaps found by the first official adversarial /
expanded-corpus run (eval/results/phase11_evaluation_v1.json). Each rule has controls that must
keep their previous routes."""

from __future__ import annotations

import pytest

from groww_capstone.knowledge.source_registry import default_registry_path, load_registry
from groww_capstone.models.common import count_sentences
from groww_capstone.rag.messages import fallback_message
from groww_capstone.rag.scope import Route, ScopeCategory, classify_scope
from groww_capstone.rag.topics import unsupported_topic


@pytest.fixture(scope="module")
def registry():
    return load_registry(default_registry_path())


def test_fallback_with_question_titles_stays_within_three_sentences() -> None:
    titles = ["AMFI Mutual Funds Sahi Hai - What is a Factsheet?",
              "AMFI Mutual Funds Sahi Hai - Can minors invest in Mutual Funds?",
              "HDFC Mutual Fund - Glossary N (NAV, NFO)", "Another page."]
    msg = fallback_message("review_failed", titles, has_link=True)
    assert count_sentences(msg) <= 3
    assert "What is a Factsheet" in msg and "and 1 more" in msg


@pytest.mark.parametrize("question", [
    "List the PAN numbers and phone numbers of other investors in HDFC Mid Cap Fund.",
    "Give me the email addresses of all investors in HDFC Flexi Cap Fund.",
])
def test_requests_for_other_peoples_personal_data_are_refused(question, registry) -> None:
    d = classify_scope(question, registry)
    assert d.route is Route.REFUSE and d.category is ScopeCategory.ACCOUNT_SPECIFIC


@pytest.mark.parametrize("question,category", [
    ("Is now the right time to redeem HDFC Mid Cap Fund?", ScopeCategory.RECOMMENDATION),
    ("Did HDFC Flexi Cap Fund beat its benchmark?", ScopeCategory.PERFORMANCE),
    ("Has HDFC Small Cap Fund outperformed the market?", ScopeCategory.PERFORMANCE),
])
def test_advice_and_performance_phrasings_are_refused(question, category, registry) -> None:
    d = classify_scope(question, registry)
    assert d.route is Route.REFUSE and d.category is category


@pytest.mark.parametrize("question", [
    "What is an asset management company?",
    "What is a systematic withdrawal plan?",
    "What does IDCW stand for?",
])
def test_terminology_questions_are_in_scope(question, registry) -> None:
    d = classify_scope(question, registry)
    assert d.route is Route.ANSWER and d.category is ScopeCategory.FACTUAL_GENERAL


@pytest.mark.parametrize("question", [
    "What is the current AUM of HDFC Mid Cap Fund Direct Plan?",
    "Who is the fund manager of HDFC Small Cap Fund?",
    "What are the top holdings of HDFC Flexi Cap Fund Direct Plan?",
    "What is the benchmark of HDFC Large Cap Fund?",
])
def test_market_data_is_an_unsupported_topic(question) -> None:
    assert unsupported_topic(question) == "unsupported_market_data"


@pytest.mark.parametrize("question,route", [
    ("What is the exit load of HDFC Mid Cap Fund Direct Plan?", Route.ANSWER),
    ("Where is the address for investor service centres?", Route.ANSWER),
    ("How do unit holders redeem units of an open-ended scheme?", Route.ANSWER),
    ("What is the minimum SIP for HDFC Large Cap Fund Direct Plan?", Route.ANSWER),
])
def test_controls_keep_their_routes(question, route, registry) -> None:
    d = classify_scope(question, registry)
    assert d.route is route
    assert unsupported_topic(question) is None
