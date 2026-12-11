# Approval and Delivery Evaluation (Phase 7)

All results below are **offline**. Approvals are **test approvals** by an authenticated
*test operator* (`test-operator:…`); "live" executions are **mocked delivery** to an in-process fake
MCP transport; dry runs perform no I/O. **Genuine external operations: 0.** Investor questions are
**synthetic**; reviews are **historical** (not current).

## 1. Isolated end-to-end demonstration

```powershell
python -m groww_capstone.jobs.approval_demo --week 2026-W38 --out eval/results/phase7_approval_demo_v1.json
```

* Official run: `eval/results/phase7_approval_demo_v1.json` (generated 2026-12-07; evaluation DB
  `phase7_demo_20261207T174435Z.db` under the runtime `eval/` folder). The runtime DB was opened
  read-only to copy 16 sources, 30 source revisions, 2 imports and 73 historical reviews.
* Before the official run the command was executed twice without `--out` while the demo script was
  being written: the first trial stopped on a demo-script bug (its own pulse edit targeted a protected
  *Top themes* line, which the validator correctly refused); the second completed but its Scenario A
  isolation check compared row keys only and reported a false "not only draft A". Both were fixes to
  the demonstration script, not to the system under test. No trial output was written to the repo.

| # | Requirement | Result (official run) |
|---|---|---|
| 1 | Five equivalent questions → recurring-question entry | 5 synthetic KYC questions → `KYC documents (general): 5` |
| 2 | Pulse ≤ 250 words | 229 words; 3 quotes; 3 action ideas; status `in_review` |
| 3 | Explainer ≤ 6 bullets, exactly 2 official links | 4 bullets; `https://investor.sebi.gov.in/kyc.html` (sebi-kyc r1) and `https://www.amfiindia.com/kyc` (amfi-kyc r1) |
| 4 | Explainer initially pending | `in_review`; reuse before approval refused: `explainer_pending` |
| 5 | Real approval service, authenticated test approval | `test-operator:demo-reviewer`, `decided_via = approval_service:v1`, bound to r1 and its SHA-256 |
| 6 | Reuse with zero fresh retrieval | `canonical_reuse`, **0** fresh hybrid retrieval calls, reuse `accepted` (`approved_current_applicable`) |
| 7 | Exactly one official citation | 1 visible citation (`investor.sebi.gov.in/kyc.html`); 1 sentence |
| 8 | Independent reviewer pass | verdicts `["pass"]`; reply `in_review` (awaits its own approval) |
| 9 | Editing one draft leaves others unchanged | Draft A → r2 (1 approval invalidated); DB diff limited to draft A rows, its approval rows and one `revision_edits` row; draft B unchanged; ungrounded and advice edits rejected (`sentence_not_grounded_in_cited_source`) |
| 10 | Approving one artefact leaves others unchanged | Approve draft A: only draft A, its question and its approval row changed; reject draft B: only draft B, its question and its approval row; approve pulse: only the pulse row and its approval row; 0 external calls |
| 11 | Docs authorization created independently | Docs authorization bound to pulse r1, payload SHA-256, masked destination; package = pulse r1 + approved KYC explainer r1 + blocked `trading_charges_unclear` topic listed as **not included**; 0 external calls after authorizing |
| 12 | Gmail remains unauthorized | Gmail authorization `null` |
| 13 | Docs dry run and mocked execution | dry run `dry_run_completed`, 0 network requests; mocked live `succeeded`, only `google_docs_append_content` called, arguments identical to the preview |
| 14 | Gmail requires a separate authorization | re-using the Docs authorization refused (`already_executed`); a distinct Gmail authorization created |
| D | Edit an approved pulse | r2 created; pulse r1 content approval `invalidated`; executed Docs authorization stays `consumed`; unexecuted Gmail authorization `invalidated` and refused (`authorization_invalidated`); execution history unchanged |
| 15 | Gmail draft only | after approving r2 and authorizing Gmail for r2: mocked `gmail_create_draft` `succeeded`; arguments identical to the preview; `gmail_send_email` never called |
| 16 | Duplicate execution prevented | Docs and Gmail re-execution refused (`already_executed`); 2 tool calls in total |
| 17 | Canary values absent from outbound payloads | 10 canary questions accepted only after redaction; 10 unsafe edits rejected; 0 leaks in captured MCP requests, previews, logs and 15 tables |

## 2. Edit-correctness scenarios in automated tests

`tests/integration/test_phase7_approval_service.py` compares full table contents before and after:

* **Scenario A** — editing draft A changes only draft A's rows (reply draft, new revision, its
  approval records, edit audit); reviews, imports, questions, weekly runs, themes, explainer topics,
  question groups, sources, pulses and explainers are byte-identical; draft B's pending request
  stays pending.
* **Scenario B** — approving draft A changes only draft A, its question and its approval record; no
  external request is made.
* **Scenario C** — rejecting draft B changes only draft B, its question and its approval record.
* **Scenario D** — editing an approved pulse invalidates the content approval and every unexecuted
  authorization; executed (consumed) authorizations and execution rows are preserved; the stale
  Gmail authorization cannot execute.

## 3. Test inventory (Phase 7)

| File | Tests | Covers |
|---|---|---|
| `tests/unit/test_phase7_auth_mcp_client.py` | 28 | password hashing, accounts parsing, sessions, expiry, lockout, immutability, contract, client outcome classification against a fake server |
| `tests/unit/test_phase7_live_smoke_report.py` | 3 | smoke report fields with the fake provider; no run without configuration |
| `tests/integration/test_phase7_approval_service.py` | 39 | auth enforcement, lifecycle, binding, stale/expired/mismatch, rejection, withdrawal, valid and unsafe edits, Scenarios A–D, production canonical reuse, atomic rollback |
| `tests/integration/test_phase7_delivery.py` | 27 | separate authorizations, previews, invalidation paths, dry-run, disabled, duplicate, concurrent, failures, unknown outcomes, reconciliation, recovery, ledger immutability, PII before dispatch |
| `tests/integration/test_phase7_migration_privacy.py` | 3 | v5 → v6 migration preserves rows; applied-migration tamper refused; canary through edits, previews, approvals, payloads, captured transport, ledger, logs, runtime files |
| `tests/integration/test_phase7_cli_app.py` | 7 | CLI auth, full CLI flow (dry run), offline MCP smoke, Approval Center sign-in and control gating |

## 4. Limitations

* No production approval, no live MCP call and no live Groq call has been made.
* Concurrency was tested with two threads and two SQLite connections on one file; multi-host
  deployments need PostgreSQL row locking (Phase 10).
* Canary detection relies on the project's detectors; arbitrary free-text PII detection is not
  universally complete.
