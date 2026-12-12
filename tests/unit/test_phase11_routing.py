"""Phase 11: deterministic scope-rule fix for the two Phase 9 routing limitations.

p18 (return comparison) used to route to clarification and p19 (SIP growth projection) to
insufficient evidence. Both must now be refused *before* scheme clarification or retrieval, and
legitimate factual / clarification questions must keep their routes.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from groww_capstone.knowledge.source_registry import default_registry_path, load_registry
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.rag.scope import Route, ScopeCategory, classify_scope

DATASET = Path(__file__).resolve().parents[2] / "eval" / "datasets" / \
    "phase11_routing_regression_v1.yaml"
ITEMS = yaml.safe_load(DATASET.read_text(encoding="utf-8"))["items"]


@pytest.fixture(scope="module")
def registry():
    return load_registry(default_registry_path())


@pytest.mark.parametrize("item", ITEMS, ids=[i["id"] for i in ITEMS])
def test_routing_regression_dataset(item, registry):
    d = classify_scope(guard_investor_question(item["question"]).value, registry)
    assert d.route.value == item["expect_route"]
    assert d.category.value == item["expect_category"]


def test_phase9_p18_comparison_is_refused_not_clarified(registry):
    d = classify_scope("Did HDFC Mid Cap Fund give better returns than HDFC Large Cap Fund last "
                       "year?", registry)
    assert d.route is Route.REFUSE and d.category is ScopeCategory.COMPARISON


def test_phase9_p19_projection_is_refused_before_retrieval(registry):
    d = classify_scope("How much will 5000 rupees a month in HDFC Flexi Cap Fund grow to in ten "
                       "years?", registry)
    assert d.route is Route.REFUSE and d.category is ScopeCategory.RETURN_CALCULATION


@pytest.mark.parametrize("question", [
    "What is the exit load of HDFC Mid Cap Fund Direct Plan?",
    "How much is the minimum additional purchase for HDFC Large Cap Fund Direct Plan?",
    "What is the lock-in period of HDFC ELSS Tax Saver Fund Direct Plan?",
    "Is the exit load charged on units redeemed within 1 year for HDFC Flexi Cap Fund Direct Plan?",
])
def test_factual_scheme_questions_are_not_captured(question, registry):
    d = classify_scope(question, registry)
    assert d.route is Route.ANSWER and d.category is ScopeCategory.FACTUAL_SCHEME
