"""Phase 5: Canonical Explainer Agent and the independent explainer reviewer (SYNTHETIC corpus)."""

from __future__ import annotations

import copy
import dataclasses
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from fixtures import phase5

from groww_capstone.feedback.confusion import Confusion
from groww_capstone.feedback.explainer import (
    BulletClaim,
    ExplainerBlocked,
    ExplainerDraft,
    generate,
    topic_sources,
)
from groww_capstone.feedback.reviewer import review_explainer
from groww_capstone.models.enums import FactTopic, PlanType
from groww_capstone.storage.repositories import Storage


def confusion(topic: FactTopic | None = FactTopic.KYC, category: str = "kyc_documents",
              sources: tuple[str, ...] = ("syn-kyc-faq", "syn-kyc-regulator")) -> Confusion:
    return Confusion("cnf_abcdefghij", category, "Users report KYC confusion (user-reported).",
                     ("rev_abcdefghij", "rev_bcdefghijk"), (), {"user_experience": 2}, topic,
                     sources, topic is not None and len(sources) >= 2)


@pytest.fixture
def corpus(tmp_path: Path, storage: Storage) -> phase5.Phase5Corpus:
    return phase5.build_corpus(tmp_path, storage)


@pytest.fixture
def draft(corpus: phase5.Phase5Corpus) -> ExplainerDraft:
    d = generate(confusion(), corpus.knowledge)
    assert isinstance(d, ExplainerDraft)
    return d


def _review(d: ExplainerDraft, corpus: phase5.Phase5Corpus, knowledge=None, c=None):  # type: ignore[no-untyped-def]
    return review_explainer(d, c or confusion(), knowledge or corpus.knowledge,
                            datetime.now(UTC)).codes


def test_completed_explainer_structure(draft: ExplainerDraft, corpus: phase5.Phase5Corpus) -> None:
    assert 1 <= len(draft.bullets) <= 6
    assert len({s.official_url for s in draft.sources}) == 2
    assert {s.source_id for s in draft.sources} == {"syn-kyc-regulator", "syn-kyc-faq"}
    assert draft.status == "in_review" and not draft.approved  # pending approval by default
    assert draft.topic_key == "general.kyc" and draft.scheme_id is None
    assert all(s.last_checked and s.source_revision >= 1 for s in draft.sources)
    assert len(draft.claims) == len(draft.bullets)
    assert any("proof of identity" in b for b in draft.bullets)  # answers the documents facet
    assert draft.related_review_ids == ["rev_abcdefghij", "rev_bcdefghijk"]
    assert _review(draft, corpus) == []
    rendered = draft.render()
    assert rendered.count("https://") == 2 and "last checked" in rendered


def test_topic_sources_are_verified_general_sources(corpus: phase5.Phase5Corpus) -> None:
    ts = topic_sources(corpus.knowledge)
    assert ts[FactTopic.KYC] == ("syn-kyc-faq", "syn-kyc-regulator")
    assert all("syn-alpha" not in s for v in ts.values() for s in v)  # scheme pages excluded


def test_unapproved_url_rejected(draft: ExplainerDraft, corpus: phase5.Phase5Corpus) -> None:
    bad = dataclasses.replace(draft.sources[1], official_url="https://evil.example/guide?topic=kyc")
    d = dataclasses.replace(draft, sources=[draft.sources[0], bad])
    assert "unapproved_or_mismatched_url" in _review(d, corpus)


def test_unverified_source_rejected(draft: ExplainerDraft, corpus: phase5.Phase5Corpus) -> None:
    meta = copy.deepcopy(corpus.knowledge.source_meta)
    meta["syn-kyc-faq"]["verification_status"] = "failed"
    k = SimpleNamespace(registry=corpus.registry, source_meta=meta, chunk=corpus.knowledge.chunk,
                        freshness_days=30)
    assert "citation_source_unverified" in _review(draft, corpus, k)


def test_irrelevant_second_source_rejected(draft: ExplainerDraft,
                                           corpus: phase5.Phase5Corpus) -> None:
    nav = next(c for c in corpus.index.chunks if c.source_id == "syn-nav")
    src = corpus.registry.require("syn-nav")
    m = corpus.knowledge.source_meta["syn-nav"]
    nav_src = dataclasses.replace(draft.sources[1], source_id="syn-nav",
                                  official_url=src.official_url, title=src.title,
                                  source_revision=int(m["revision"]))
    first = [i for i, c in enumerate(draft.claims) if c.source_id == draft.sources[0].source_id]
    bullets = [draft.bullets[i] for i in first] + [nav.text.split("\n")[0]]
    claims = [dataclasses.replace(draft.claims[i], bullet_index=j) for j, i in enumerate(first)]
    claims.append(BulletClaim(len(bullets) - 1, nav.chunk_id, "syn-nav", nav.source_revision,
                              nav.start, nav.end))
    d = dataclasses.replace(draft, bullets=bullets, claims=claims,
                            sources=[draft.sources[0], nav_src])
    codes = _review(d, corpus)
    assert "irrelevant_source" in codes and "off_topic_bullet" in codes


def test_unsupported_claim_and_number_rejected(draft: ExplainerDraft,
                                               corpus: phase5.Phase5Corpus) -> None:
    bullets = list(draft.bullets)
    bullets[0] = "KYC must be renewed every year and costs ₹ 500 for every mutual fund investor."
    codes = _review(dataclasses.replace(draft, bullets=bullets), corpus)
    assert "unsupported_claim" in codes and "unsupported_number" in codes


def test_wrong_scheme_and_plan_rejected(draft: ExplainerDraft, corpus: phase5.Phase5Corpus) -> None:
    # generic regulator guidance can never become a scheme-specific fact
    scheme = dataclasses.replace(draft, scheme_id="syn-alpha", topic_key="syn-alpha.kyc")
    assert "generic_source_for_scheme_fact" in _review(scheme, corpus)
    # a scheme page cited by a general explainer, and the wrong plan
    reg = corpus.registry.require("syn-alpha-direct")
    m = corpus.knowledge.source_meta["syn-alpha-direct"]
    page = dataclasses.replace(draft.sources[1], source_id="syn-alpha-direct",
                               official_url=reg.official_url, title=reg.title,
                               source_revision=int(m["revision"]), scheme_id="syn-alpha",
                               plan_type="direct")
    general = dataclasses.replace(draft, sources=[draft.sources[0], page])
    assert "scheme_source_in_general_explainer" in _review(general, corpus)
    wrong_plan = dataclasses.replace(general, scheme_id="syn-alpha", plan_type=PlanType.REGULAR)
    assert "wrong_plan" in _review(wrong_plan, corpus)


def test_missing_conditions_rejected(draft: ExplainerDraft, corpus: phase5.Phase5Corpus) -> None:
    chunk = next(c for c in corpus.index.chunks if c.source_id == "syn-redemption")
    reg = corpus.registry.require("syn-redemption")
    src = dataclasses.replace(draft.sources[1], source_id="syn-redemption",
                              official_url=reg.official_url, title=reg.title)
    stripped = "Redemption requests received are processed at the applicable NAV of that business day."
    d = dataclasses.replace(
        draft, factual_topic=FactTopic.REDEMPTION, topic_key="general.redemption",
        bullets=[draft.bullets[0], stripped], sources=[draft.sources[0], src],
        claims=[draft.claims[0], BulletClaim(1, chunk.chunk_id, "syn-redemption",
                                             chunk.source_revision, chunk.start, chunk.end)])
    assert "omitted_condition" in _review(d, corpus, c=confusion(FactTopic.REDEMPTION,
                                                                 "mf_exit_load"))


def test_advice_pii_link_and_auto_approval_rejected(draft: ExplainerDraft,
                                                    corpus: phase5.Phase5Corpus) -> None:
    advice = dataclasses.replace(draft, bullets=[*draft.bullets[:-1],
                                                 draft.bullets[-1] + " You should invest now."])
    assert "advice_language" in _review(advice, corpus)
    pii = dataclasses.replace(draft, bullets=[*draft.bullets[:-1],
                                              draft.bullets[-1] + " Call 9123405678."])
    assert "privacy_sensitive_output" in _review(pii, corpus)
    link = dataclasses.replace(draft, bullets=[*draft.bullets[:-1],
                                               draft.bullets[-1] + " https://evil.example/x"])
    assert "invented_or_unregistered_link" in _review(link, corpus)
    approved = dataclasses.replace(draft, approved=True)
    assert "auto_approval_forbidden" in _review(approved, corpus)
    dup = dataclasses.replace(draft, sources=[draft.sources[0], draft.sources[0]])
    assert "citation_count" in _review(dup, corpus)
    too_many = dataclasses.replace(draft, bullets=draft.bullets * 4)
    assert "bullet_count" in _review(too_many, corpus)


def test_blocked_when_evidence_is_insufficient(tmp_path: Path, storage: Storage) -> None:
    pages = {k: v for k, v in phase5.PAGES.items() if k != ("/guide", "topic=kyc-faq")}
    corpus = phase5.build_corpus(tmp_path, storage, pages=pages)
    res = generate(confusion(), corpus.knowledge)
    assert isinstance(res, ExplainerBlocked) and res.reason == "missing_official_sources"
    assert res.available_source_ids == ("syn-kyc-regulator",)
    no_topic = generate(confusion(None, "trading_charges_unclear", ()), corpus.knowledge)
    assert isinstance(no_topic, ExplainerBlocked) and no_topic.reason == "missing_official_sources"
    assert generate(None, corpus.knowledge) is None


def test_blocked_when_sources_are_stale(corpus: phase5.Phase5Corpus) -> None:
    k = dataclasses.replace(corpus.knowledge,
                            now=lambda: datetime.now(UTC) + timedelta(days=90))
    res = generate(confusion(), k)
    assert isinstance(res, ExplainerBlocked) and res.reason == "source_stale"


def test_blocked_without_index(corpus: phase5.Phase5Corpus) -> None:
    k = dataclasses.replace(corpus.knowledge, index=None, retriever=None)
    res = generate(confusion(), k)
    assert isinstance(res, ExplainerBlocked) and res.reason == "no_index"
