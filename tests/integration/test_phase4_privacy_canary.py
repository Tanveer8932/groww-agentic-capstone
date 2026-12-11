"""Phase 4 privacy canary: synthetic PAN, Aadhaar, account number, OTP, and phone values are pushed
through the REAL investor path — queue intake, the three-agent graph (with a fake LLM so provider
payloads can be captured), reviewer, draft persistence, CLI output — repeated and reformatted.

Afterwards the database file, every runtime file, logs, captured provider payloads, reviewer
findings, decision traces, CLI output, and error outputs are scanned. Canary values are never
printed by these assertions.
"""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

from fixtures.phase3_corpus import build_synthetic_corpus
from fixtures.phase4 import AGREE, PLAN_OK, investor_context, llm_client, make_service
from fixtures.synthetic import CANARIES, spaced

from groww_capstone.jobs import investor_queue as queue_cli
from groww_capstone.llm.fake import FakeProvider
from groww_capstone.logging import configure_logging
from groww_capstone.models.enums import QuestionOrigin
from groww_capstone.privacy.detector import PLACEHOLDER_RE
from groww_capstone.storage.db import Database
from groww_capstone.storage.repositories import Storage

KEYS = ("pan", "aadhaar", "account", "otp", "phone")


def _inputs() -> list[str]:
    c = CANARIES
    return [
        f"My PAN is {c['pan']}, what is the exit load of Synthetic Alpha Fund?",
        f"pan {c['pan'].lower()} again {c['pan']} - minimum SIP of Synthetic Beta Fund?",
        f"Aadhaar {spaced(c['aadhaar'])} for KYC, what documents are needed?",
        f"aadhaar {c['aadhaar']}",  # identifier only
        f"Refund to account {c['account']} - what is the exit load of Synthetic Gamma Fund?",
        f"The OTP is {c['otp']}; OTP {' '.join(c['otp'])}. What is the lock-in of Synthetic Alpha?",
        f"Call me on +91 {c['phone'][:5]} {c['phone'][5:]} about the exit load",
        f"{c['phone']}",  # identifier only
        "Should I buy Synthetic Alpha Fund? " + ", ".join(f"{k} {CANARIES[k]}" for k in KEYS),
    ]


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


def test_no_canary_reaches_any_investor_loop_boundary(tmp_path: Path, monkeypatch,
                                                      capsys) -> None:
    runtime = tmp_path / "runtime"
    log_file = runtime / "logs" / "app.log"
    stream = io.StringIO()
    configure_logging("DEBUG", stream=stream, log_file=log_file)
    db = Database(runtime / "capstone.db")
    db.migrate()
    storage = Storage(db)
    corpus = build_synthetic_corpus(tmp_path / "corpus", storage)
    fake = FakeProvider([PLAN_OK, json.dumps({"sentences": []}), AGREE] * 40)
    svc = make_service(corpus, storage,
                       context_factory=lambda: investor_context(corpus),
                       llm_factory=lambda: llm_client(fake, max_requests=6))

    results, errors = [], []
    clean = ["What is the exit load of Synthetic Alpha Fund?",
             "Smallest SIP instalment for Synthetic Alpha Fund Direct Plan?"]
    for text in _inputs() * 2 + clean:  # canaries repeated; clean questions exercise the LLM
        r = svc.submit(text, QuestionOrigin.USER_SUBMITTED)
        results.append(repr(r) + r.public_message + json.dumps(r.categories or {}))
        if not r.accepted:
            errors.append(r.public_message)
    outcomes = svc.process_pending(limit=50)
    assert outcomes and all(o.status == "completed" for o in outcomes)
    # the bare phone number is rejected (twice); "aadhaar <number>" keeps a word after redaction
    # and is accepted in redacted form only
    assert sum(1 for r in results if "accepted=False" in r) == 2

    # every reachable read path
    dumps = []
    for q in storage.investor_queue.list_questions(limit=100):
        dumps.append(json.dumps(q, default=str))
        view = storage.investor_queue.draft_for_question(q["question_id"])
        dumps.append(json.dumps(view, default=str))
        dumps.append(json.dumps(storage.investor_queue.reviews_for_draft(view["draft_id"]),
                                default=str))
        dumps.append(json.dumps(storage.investor_queue.runs_for_question(q["question_id"]),
                                default=str))
    stored_texts = [storage.investor_queue.get(q["question_id"]).text
                    for q in storage.investor_queue.list_questions(limit=100)]
    dumps.append(json.dumps(stored_texts))
    # the CLI paths print stored data only
    monkeypatch.setenv("RUNTIME_DATA_DIR", str(runtime))
    qid = storage.investor_queue.list_questions(limit=1)[0]["question_id"]
    storage.close()
    for cmd in (["list"], ["show-draft", "--question-id", qid], ["findings", "--question-id", qid],
                ["trace", "--question-id", qid]):
        assert queue_cli.run(cmd) == 0
    assert queue_cli.run(["submit", "--question", CANARIES["phone"]]) == 3  # rejected
    assert queue_cli.run(["submit", "--question", f"pan {CANARIES['pan']} exit load?"]) == 0
    cli_out = capsys.readouterr().out
    for handler in logging.getLogger("groww_capstone").handlers:
        handler.flush()

    _assert_absent("\n".join(results), "submission results")
    _assert_absent("\n".join(errors), "error outputs")
    _assert_absent("\n".join(dumps), "queue, drafts, reviewer findings, traces")
    _assert_absent(cli_out, "CLI output")
    _assert_absent(stream.getvalue(), "log stream")
    _assert_absent(log_file.read_text(encoding="utf-8"), "log file")
    payloads = json.dumps([{"system": r.system, "messages": r.messages} for r in fake.requests])
    assert fake.requests  # the agents really did call the (fake) provider
    # Stronger than "redacted": a question that carried an identifier is refused by the
    # deterministic router (account-specific) before any agent calls a model, so not even its
    # placeholder text is sent to a provider.
    assert not PLACEHOLDER_RE.search(payloads)
    assert any(PLACEHOLDER_RE.search(t) for t in stored_texts)  # ...though the queue holds them
    _assert_absent(payloads, "provider request payloads")
    _assert_absent(json.dumps(fake.responses), "provider responses")
    for path in runtime.rglob("*"):
        if path.is_file():
            _assert_absent(path.read_bytes().decode("utf-8", errors="ignore"),
                           f"runtime file {path.name}")
    # sanity: the canaries were really in the inputs
    assert any(n in "\n".join(_inputs()) for n in _needles())
