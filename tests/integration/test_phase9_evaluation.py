"""Phase 9: evaluation helpers, result-file integrity, and dashboard rendering of Phase 9 evidence.

Canary values are generated per test (FICTIONAL) and never printed. The result-file checks run
only when ``eval/results/phase9_evaluation_v1.json`` exists (results are not committed).
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from groww_capstone.jobs.phase9_eval import _luhn_complete, canary_variants, leak_hits, make_canaries
from groww_capstone.privacy.detector import default_service
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.ui import readmodels as rm

RESULTS = Path(__file__).resolve().parents[2] / "eval" / "results" / rm.PHASE9_RESULTS_FILE


# ------------------------------------------------------------------ canaries and leak scanning
def test_every_canary_variant_is_detected_and_redacted() -> None:
    c = make_canaries()
    variants = canary_variants(c)
    assert {v[0] for v in variants} >= {"pan", "aadhaar", "bank_account", "otp", "phone",
                                         "email", "upi", "card"}
    for _cat, _name, text in variants:
        assert default_service.detect(text).has_findings
        safe = guard_investor_question(text + " What is an exit load?").value
        assert leak_hits(safe, c) == []  # the persisted form carries no canary


def test_leak_scanner_finds_reformatted_values_but_not_hash_fragments() -> None:
    c = make_canaries()
    a, ph = c["aadhaar"], c["phone"]
    assert "aadhaar" in leak_hits(f"x {a[:4]}-{a[4:8]} {a[8:]} y", c)
    assert "phone" in leak_hits(f"+91 {ph[:5]} {ph[5:]}", c)
    assert "pan" in leak_hits(c["pan"].lower(), c)
    assert "email" in leak_hits(c["email"].upper(), c)
    # a 6-digit OTP embedded inside a longer digit run (e.g. a hash) is not a hit
    assert leak_hits("deadbeef1" + c["otp"] + "2cafe", c) == []
    digest = hashlib.sha256(b"unrelated").hexdigest()
    assert leak_hits(digest, c) == [] or c["otp"] in digest


def test_generated_card_canary_is_luhn_valid() -> None:
    num = _luhn_complete("4" + "12345678901234")
    total = 0
    for i, d in enumerate(reversed([int(x) for x in num])):
        d = d * 2 if i % 2 else d
        total += d - 9 if d > 9 else d
    assert total % 10 == 0 and len(num) == 16


# ------------------------------------------------------------------ read models
def test_phase9_rows_derive_from_data_and_handle_missing_file() -> None:
    assert rm.phase9_rows(None) == [] and rm.phase9_claim_rows(None) == []
    data = {"claims": {"total": 16, "grounded": 15, "compliant": 16, "items": [
        {"claim_id": "C01", "workflow": "w", "evidence_type": "official_source", "claim": "x",
         "source_id": "s", "source_revision": 1, "last_checked": "2026-12-06",
         "grounding_verdict": "not_grounded", "compliance_verdict": "compliant",
         "failure_reason": "empty_excerpt"}]},
        "privacy": {"variants_tested": 17, "leaks_found": 2},
        "totals": {"genuine_external_operations": 0}}
    rows = {r["result"]: r["value"] for r in rm.phase9_rows(data)}
    assert rows["Claims grounded"] == "15/16" and rows["Privacy leaks found"] == "2"
    assert rows["Investor outcomes matching expectation"] == "unavailable"
    claim = rm.phase9_claim_rows(data)[0]
    assert claim["failure"] == "empty_excerpt" and claim["grounding"] == "not_grounded"


# ------------------------------------------------------------------ official result integrity
@pytest.mark.skipif(not RESULTS.is_file(), reason="Phase 9 results file not present")
def test_official_phase9_results_are_internally_consistent() -> None:
    r = json.loads(RESULTS.read_text(encoding="utf-8"))
    claims = r["claims"]
    items = claims["items"]
    assert claims["total"] == len(items) >= 15
    assert len({i["claim_id"] for i in items}) == len(items)
    # within a workflow kind no claim is counted twice; across workflows an explainer bullet may
    # repeat an investor sentence (distinct artefacts) -- unique claim texts must still be >= 15
    for kind in ("investor_reply", "canonical_explainer"):
        keyed = [(i["claim"], i["source_id"], i["chunk_id"]) for i in items
                 if i["workflow"].startswith(kind)]
        assert len(keyed) == len(set(keyed))
    assert len({(i["claim"], i.get("source_id")) for i in items}) >= 15
    assert claims["grounded"] == sum(i["grounding_verdict"] == "grounded" for i in items)
    assert claims["compliant"] == sum(i["compliance_verdict"] == "compliant" for i in items)
    assert claims["failures"] == [i["claim_id"] for i in items if i["failure_reason"]]
    for i in items:
        if i["evidence_type"] == "official_source":
            assert i["source_id"] and i["source_revision"] and i["chunk_id"]
        else:
            assert i["review_evidence_ids"] and all(x.startswith("rev_")
                                                    for x in i["review_evidence_ids"])
    inv = r["investor_loop"]["summary"]
    assert inv["accounted_for"]["passed"] == inv["total"]
    t = r["totals"]
    assert t["genuine_external_operations"] == 0 and t["live_executions"] == 0
    assert t["network_requests_to_fake_transport"] == 0
    assert r["scheduler"]["first"]["external_actions_executed"] == 0
    assert r["direction_b"]["connected_pulse"]["obsolete_not_connected_message"] is False
    # the results file itself carries no canary-like identifier the detector would flag
    for row in r["privacy"]["detector_by_variant"]:
        assert set(row) == {"category", "variant", "detected", "detected_categories"}


# ------------------------------------------------------------------ dashboard
def _at(page: str):  # type: ignore[no-untyped-def]
    from streamlit.testing.v1 import AppTest

    return AppTest.from_file(str(Path(__file__).resolve().parents[2] / "app" / "views" / page),
                             default_timeout=180)


def _text(at) -> str:  # type: ignore[no-untyped-def]
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption]
    parts += [h.value for h in at.subheader] + [e.label for e in at.expander]
    parts += [str(x.value) for x in at.info] + [str(x.value) for x in at.warning]
    for df in at.dataframe:
        parts.append(df.value.to_string())
    return "\n".join(str(p) for p in parts).replace(chr(92), "")  # drop markdown escapes


def test_evaluations_page_shows_phase9_from_file(clean_env: Path) -> None:
    at = _at("evaluations.py").run()
    assert not at.exception
    text = _text(at)
    assert "Assembled-system evaluation (Phase 9)" in text
    data = rm.load_result(rm.PHASE9_RESULTS_FILE)
    if data is None:
        assert "not available" in text
    else:
        c = data["claims"]
        assert f"{c['grounded']}/{c['total']}" in text  # value comes from the file


def test_scheduler_status_on_overview_and_weekly_pulse(clean_env: Path) -> None:
    at = _at("overview.py").run()
    assert not at.exception
    text = _text(at)
    assert "Weekly scheduler:" in text and "not configured" in text and "none recorded" in text


def test_scheduler_runs_appear_once_persisted(clean_env: Path) -> None:
    from groww_capstone.config import load_settings
    from groww_capstone.scheduling.weekly import WeeklySchedule, WeeklyScheduler
    from groww_capstone.storage.factory import open_storage

    settings = load_settings()
    storage = open_storage(settings)
    try:
        sched = WeeklyScheduler(storage, lambda: None,  # type: ignore[arg-type,return-value]
                                WeeklySchedule.from_settings(settings), min_reviews=10,
                                live_max_age_days=14,
                                now=lambda: datetime(2026, 12, 14, 4, 0, tzinfo=UTC))
        out = sched.tick(trigger_source="test")
        assert (out.status, out.reason_code) == ("insufficient_data", "no_live_data")
    finally:
        storage.close()
    at = _at("settings.py").run()
    assert not at.exception
    text = _text(at)
    assert "2026-W50 · insufficient_data (no_live_data)" not in text  # trigger was 'test'
    assert "none recorded" in text  # only scheduler-triggered runs count as scheduled evidence
    at = _at("overview.py").run()
    assert "2026-W50" in _text(at) and "via test" in _text(at)


def test_overview_separates_synthetic_fixture_reviews(clean_env: Path, tmp_path: Path) -> None:
    from fixtures import phase5
    from groww_capstone.config import load_settings
    from groww_capstone.feedback.ingestion import import_reviews_csv
    from groww_capstone.models.enums import DatasetKind
    from groww_capstone.storage.factory import open_storage

    storage = open_storage(load_settings())
    try:
        path = phase5.write_reviews_csv(tmp_path / "fixture.csv", phase5.REVIEWS[:4], "fx")
        import_reviews_csv(path, storage=storage, dataset_kind=DatasetKind.HISTORICAL,
                           source_label="synthetic-eval")
        assert rm.synthetic_fixture_reviews(storage) == 4
    finally:
        storage.close()
    text = _text(_at("overview.py").run())
    assert "4 of 4 stored reviews come from SYNTHETIC fixture imports" in text
