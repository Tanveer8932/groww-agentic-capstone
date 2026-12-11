"""Phase 6 privacy canary through BOTH connected loops.

Synthetic PAN, Aadhaar, account-number, OTP and phone canaries — repeated and reformatted — are
submitted as investor questions in the week whose pulse is then generated with recurring-question
grouping, explainer generation and canonical reuse (isolated approval fixture). Afterwards the DB
file, every runtime file, logs, weekly and investor traces, frequency groups, pulse, explainer and
reuse log are scanned. Canary values are never printed.
"""

from __future__ import annotations

import io
from pathlib import Path

from fixtures.phase6 import KYC_DOCS_PARAPHRASES, approve_fixture, build_loops
from fixtures.synthetic import CANARIES, spaced

from groww_capstone.logging import configure_logging
from groww_capstone.storage.db import Database
from groww_capstone.storage.repositories import Storage

KEYS = ("pan", "aadhaar", "account", "otp", "phone")


def _needles() -> set[str]:
    out: set[str] = set()
    for k in KEYS:
        v = CANARIES[k]
        out |= {v, v.lower()}
        digits = "".join(ch for ch in v if ch.isdigit())
        if len(digits) >= 6:
            out.add(digits)
    return out


def _assert_absent(blob: str, where: str) -> None:
    flat = "".join(ch for ch in blob if ch.isalnum()).lower()
    leaked = [n for n in _needles() if n.lower() in blob.lower() or n.lower() in flat]
    assert not leaked, f"{len(leaked)} canary value(s) reached {where}"


def test_no_canary_reaches_either_loop(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    stream = io.StringIO()
    configure_logging("DEBUG", stream=stream, log_file=runtime / "logs" / "app.log")
    db = Database(runtime / "capstone.db")
    db.migrate()
    storage = Storage(db)
    loops = build_loops(tmp_path / "w", storage)
    c = CANARIES
    risky = [
        f"My PAN is {c['pan']}, what documents are required for KYC?",
        f"pan {c['pan'].lower()} — which documents do I need to submit for KYC?",
        f"Aadhaar {spaced(c['aadhaar'])}: what proofs are needed to complete mutual fund KYC?",
        f"aadhaar {c['aadhaar']}",
        f"Account {c['account']} — what documents are needed to complete KYC?",
        f"OTP {c['otp']} / {' '.join(c['otp'])}: which documents are required to complete my KYC?",
        f"Call +91 {c['phone'][:5]} {c['phone'][5:]} — what documents are required for KYC?",
        f"{c['phone']}",
    ] * 2
    accepted = sum(1 for q in risky if loops.ask(q) is not None)
    for q in KYC_DOCS_PARAPHRASES[:5]:
        loops.ask(q)
    out = loops.run_week()
    assert out.status == "awaiting_approval"
    # identifier-only input is rejected before storage; questions that carried an identifier
    # are stored redacted and routed as account-specific, so neither ever counts
    occurrences = storage.question_frequency.occurrences("2026-W10", include_synthetic=True)
    assert accepted < len(risky) and len(occurrences) == 5
    assert not any(o.was_redacted for o in occurrences)
    redacted = db.query("SELECT COUNT(*) n FROM investor_questions WHERE was_redacted = 1"
                        " AND frequency_eligible = 1")[0]["n"]
    assert redacted == 0
    eid = storage.weekly.list_explainers()[0]["explainer_id"]
    approve_fixture(storage, eid)
    loops.ask(f"PAN {c['pan']} - what documents must be provided to complete KYC?")
    loops.ask("What documents must be provided to complete KYC?")

    # ---- scan every persisted table as text
    tables = [r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")]
    for t in tables:
        rows = db.query(f"SELECT * FROM {t}")  # noqa: S608 - table names from sqlite_master
        _assert_absent("\n".join(str(tuple(r)) for r in rows), f"table {t}")
    group_rows = db.query("SELECT representative_question FROM question_group_results")
    assert all("[" not in r[0] for r in group_rows)  # redacted text is never a representative
    db.close()
    for f in runtime.rglob("*"):
        if f.is_file():
            _assert_absent(f.read_bytes().decode("utf-8", "ignore"), f"runtime file {f.name}")
    _assert_absent(stream.getvalue(), "logs")
