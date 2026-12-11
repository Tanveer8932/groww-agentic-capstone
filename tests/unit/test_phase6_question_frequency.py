"""Phase 6 semantic question grouping (unit). SYNTHETIC occurrences; stub embedders are test doubles
(never reported as semantic quality). A separate test uses the real cached BGE model when present."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from fixtures.phase6 import ConstantEmbedder, TableEmbedder

from groww_capstone.feedback import question_frequency as QF
from groww_capstone.storage.question_frequency import QuestionOccurrence

T0 = datetime(2026, 3, 4, 6, 0, tzinfo=UTC)
WEEK = "2026-W10"
EXIT = ("exit_load", "exit_load", "hdfc-mid-cap", "direct")


def occ(i: int, text: str, part: tuple[str, str, str, str] = EXIT, *, week: str = WEEK,
        origin: str = "user_submitted", redacted: bool = False, oid: str | None = None
        ) -> QuestionOccurrence:
    topic, facet, scheme, plan = part
    letters = "".join(chr(97 + int(d)) for d in f"{i:08d}")
    return QuestionOccurrence(
        occurrence_id=oid or f"occ_{letters}", question_id=f"qst_{letters}", origin=origin,
        received_at=T0 + timedelta(minutes=i), iso_week=week, text=text, text_sha256=None,
        was_redacted=redacted, topic=topic, facet=facet,
        scheme_id=None if scheme == "general" else scheme,
        scheme_name="HDFC Mid Cap Fund" if scheme == "hdfc-mid-cap" else (
            "HDFC Small Cap Fund" if scheme == "hdfc-small-cap" else None),
        plan_type=None if plan == "unspecified" else plan)


def run(items: list[QuestionOccurrence], emb=None, synthetic: bool = False) -> QF.FrequencyAnalysis:  # type: ignore[no-untyped-def]
    return QF.analyse(items, iso_week=WEEK, include_synthetic=synthetic,
                      embedder=emb or ConstantEmbedder())


# ------------------------------------------------------------------ partition (never merged)
@pytest.mark.parametrize("other", [
    ("exit_load", "exit_load", "hdfc-small-cap", "direct"),   # different scheme
    ("exit_load", "exit_load", "hdfc-mid-cap", "regular"),    # different plan
    ("expense_ratio", "expense_ratio", "hdfc-mid-cap", "direct"),  # different topic
    ("exit_load", "exit_load.period", "hdfc-mid-cap", "direct"),   # different facet
    ("exit_load", "exit_load", "general", "unspecified"),     # general vs scheme-specific
])
def test_different_partitions_never_group(other: tuple[str, str, str, str]) -> None:
    a = run([occ(1, "What is the exit load?"), occ(2, "What is the exit load?", other)])
    assert len(a.groups) == 2 and all(g.count == 1 for g in a.groups)


def test_minimum_sip_and_lumpsum_are_different_facets() -> None:
    sip = ("minimum_investment", "minimum_investment.sip", "hdfc-mid-cap", "direct")
    lump = ("minimum_investment", "minimum_investment.lumpsum", "hdfc-mid-cap", "direct")
    a = run([occ(1, "minimum amount?", sip), occ(2, "minimum amount?", lump)])
    assert len(a.groups) == 2


def test_exact_duplicate_wording_groups_without_embedding_agreement() -> None:
    # orthogonal vectors for everything: only the exact-normalised rule can merge
    emb = TableEmbedder({})
    a = run([occ(1, "What is the exit load of HDFC Mid Cap Fund Direct Plan?"),
             occ(2, "what is the EXIT LOAD of hdfc mid cap fund (direct plan)")], emb)
    assert len(a.groups) == 1 and a.groups[0].count == 2
    assert a.groups[0].confidence["exact_normalized_pairs"] == 1


def test_synonyms_are_canonicalised_before_embedding() -> None:
    n1 = QF.normalize("How much is the redemption charge for HDFC Mid Cap Direct?",
                      ["HDFC Mid Cap Fund", "HDFC Mid Cap"])
    n2 = QF.normalize("What are the withdrawal charges applicable to HDFC Mid Cap Fund Direct Plan?",
                      ["HDFC Mid Cap Fund", "HDFC Mid Cap"])
    assert "exit load" in n1 and "exit load" in n2
    assert "hdfc" not in n1 and "direct" not in n2


def test_answer_changing_qualifier_splits_even_at_similarity_one() -> None:
    a = run([occ(1, "What is the exit load of HDFC Mid Cap Direct?"),
             occ(2, "Is exit load charged when I switch units of HDFC Mid Cap Direct?")])
    assert len(a.groups) == 2


def test_ambiguous_intent_is_conservative_complete_linkage() -> None:
    """A~B and B~C above the threshold but A!~C: all three may never share one group."""
    na, nb, nc = "alpha question", "beta question", "gamma question"
    emb = TableEmbedder({na: [1.0, 0.0, 0.0, 0.0], nb: [0.92, 0.39, 0.0, 0.0],
                         nc: [0.70, 0.71, 0.0, 0.0]})
    a = run([occ(1, na), occ(2, nb), occ(3, nc)], emb)
    assert sorted(g.count for g in a.groups) == [1, 2]
    for g in a.groups:
        assert g.confidence["min_pair_similarity"] >= QF.BGE_SIMILARITY_THRESHOLD or g.count == 1


def test_general_partition_uses_stricter_threshold() -> None:
    general = ("general", "general", "general", "unspecified")
    na, nb = "alpha question", "beta question"
    emb = TableEmbedder({na: [1.0, 0.0, 0.0, 0.0], nb: [0.87, 0.493, 0.0, 0.0]})  # ~0.87
    assert len(run([occ(1, na), occ(2, nb)], emb).groups) == 1  # exit_load partition: >= 0.85
    assert len(run([occ(1, na, general), occ(2, nb, general)], emb).groups) == 2  # needs 0.90


# ------------------------------------------------------------------ counting and the trigger
@pytest.mark.parametrize("n,triggered", [(4, False), (5, True), (6, True)])
def test_five_question_threshold(n: int, triggered: bool) -> None:
    a = run([occ(i, "What is the exit load?") for i in range(n)])
    assert a.groups[0].count == n and a.groups[0].triggered is triggered
    assert (a.triggered != []) is triggered


def test_counts_distinct_occurrence_ids_not_rows() -> None:
    same = [occ(1, "What is the exit load?", oid="occ_aaaaaaaa")] * 3
    a = run([*same, occ(2, "What is the exit load?")])
    assert a.groups[0].count == 2 and a.eligible_count == 2


def test_cross_week_occurrences_count_independently() -> None:
    items = [occ(i, "What is the exit load?") for i in range(3)]
    items += [occ(10 + i, "What is the exit load?", week="2026-W11") for i in range(3)]
    a = run(items)
    assert a.eligible_count == 3 and a.groups[0].count == 3 and not a.triggered


def test_synthetic_excluded_unless_demonstration() -> None:
    items = [occ(i, "What is the exit load?", origin="synthetic_fixture") for i in range(5)]
    assert run(items).groups == []
    demo = run(items, synthetic=True)
    assert demo.groups[0].count == 5 and demo.groups[0].synthetic_count == 5 and demo.has_synthetic


def test_grouping_is_deterministic_and_group_ids_stable() -> None:
    items = [occ(i, t) for i, t in enumerate(["What is the exit load?", "exit load please",
                                              "What is the exit load?", "Exit load details?"])]
    a1 = run(items)
    shuffled = items[:]
    random.Random(7).shuffle(shuffled)
    a2 = run(shuffled)
    assert [(g.group_id, g.occurrence_ids) for g in a1.groups] == [
        (g.group_id, g.occurrence_ids) for g in a2.groups]
    assert a1.fingerprint == a2.fingerprint and a1.analysis_id == a2.analysis_id
    # a sixth occurrence joins the same group and keeps its ID; the fingerprint changes
    a3 = run([*items, occ(9, "What is the exit load?")])
    assert a3.groups[0].group_id == a1.groups[0].group_id and a3.fingerprint != a1.fingerprint


def test_ranking_count_then_time() -> None:
    other = ("expense_ratio", "expense_ratio", "hdfc-mid-cap", "direct")
    a = run([occ(1, "ter?", other), *[occ(10 + i, "exit load?") for i in range(3)],
             occ(2, "ter?", other)])
    assert [g.count for g in a.groups] == [3, 2] and [g.rank for g in a.groups] == [1, 2]


def test_representative_skips_redacted_text_and_falls_back_to_label() -> None:
    a = run([occ(1, "What is the exit load [REDACTED]?", redacted=True)])
    g = a.groups[0]
    assert g.representative_question == g.display_label == (
        "Exit load (HDFC Mid Cap Fund, Direct Plan)")
    assert g.confidence["representative"] == "code_owned_label"


# ------------------------------------------------------------------ real BGE (optional, offline)
def _bge():  # type: ignore[no-untyped-def]
    from groww_capstone.config import load_settings
    from groww_capstone.knowledge.embeddings import FastEmbedEmbedder

    cache = load_settings().model_cache_dir
    if cache is None or not Path(cache).exists():
        return None
    try:
        emb = FastEmbedEmbedder(cache_dir=cache, local_files_only=True)
        emb.embed_passages(["probe"])
        return emb
    except Exception:  # noqa: BLE001 - the model is simply unavailable offline
        return None


def test_bge_groups_brief_paraphrases_and_keeps_switching_separate() -> None:
    emb = _bge()
    if emb is None:
        pytest.skip("cached BGE model not available offline")
    texts = ["What is the exit load of HDFC Mid Cap Fund Direct Plan?",
             "How much is the redemption charge for HDFC Mid Cap Direct?",
             "What fee applies when redeeming HDFC Mid Cap Direct Plan units?",
             "Tell me the exit-load conditions for HDFC Mid Cap Direct.",
             "What are the withdrawal charges applicable to HDFC Mid Cap Fund Direct Plan?",
             "Is exit load charged when I switch units of HDFC Mid Cap Fund Direct Plan?"]
    a = QF.analyse([occ(i, t) for i, t in enumerate(texts)], iso_week=WEEK,
                   include_synthetic=False, embedder=emb,
                   scheme_aliases=lambda s: ["HDFC Mid Cap Fund", "HDFC Mid Cap"])
    assert [g.count for g in a.groups] == [5, 1] and a.groups[0].triggered
    assert np.isclose(a.groups[0].confidence["similarity_threshold"], 0.85)
