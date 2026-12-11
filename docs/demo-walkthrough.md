# Five-Minute Demonstration Walkthrough (Phase 8)

Everything runs locally against an **isolated demonstration database**. Investor questions are
**synthetic**, reviews are **historical** (not current), nothing is approved automatically, and
external actions are **dry runs** — no Google Workspace call is made.

## Preparation (once, before the demo)

```powershell
# 1. Create the isolated demonstration DB (runtime DB opened read-only; nothing approved)
.\.venv\Scripts\python -m groww_capstone.jobs.ui_demo prepare --week 2026-W38
#    -> prints database_url, e.g. sqlite:///C:/Users/<you>/AppData/Local/groww-agentic-capstone/demo/ui_demo_<stamp>.db

# 2. Your own operator account (no demo identities are created for you)
.\.venv\Scripts\python -m groww_capstone.jobs.approvals hash-password

# 3. In a new PowerShell window (values stay in this window only)
$env:DATABASE_URL = "<database_url from step 1>"
$env:EXTERNAL_ACTION_MODE = "dry_run"
$env:OPERATOR_ACCOUNTS = "<your-id>:<hash from step 2>"
$env:GOOGLE_DOCS_DOCUMENT_ID = "<a document ID you are allowed to show>"   # only for the preview
$env:GMAIL_DRAFT_RECIPIENTS = "<an address you are allowed to show>"         # only for the preview
.\.venv\Scripts\python -m streamlit run app/streamlit_app.py
```

`prepare` copies source metadata and the 73 historical reviews, then submits and processes five
equivalent **synthetic** KYC questions through the real investor service, timed inside 2026-W38 so
the historical weekly run can count them. Every page then shows an *Isolated demonstration
database* banner. To return to the normal runtime, close that window (or `Remove-Item
Env:DATABASE_URL`).

## The five minutes

| Min | Page | Do | Point out |
|---|---|---|---|
| 0:00 | Overview | Open the app | Live counts (5 synthetic-labelled questions, 73 historical reviews), historical label, loop diagram, honest integration health (*Not configured*, *Configured · not verified*, never a fake green) |
| 0:40 | Investor Queue | Select one of the five seeded questions | Draft, SEBI/AMFI citation with last-checked date, reviewer tabs, recorded execution path, internal routing note kept separate |
| 1:20 | Weekly Pulse | Historical · `2026-W38` · tick *Include SYNTHETIC demonstration questions* · **Run weekly analysis** | Themes chart (real historical reviews), pulse 229/250 words, 3 quotes, 3 actions; *Recurring questions* shows **5/5 reached threshold** with the synthetic warning; *Canonical explainers*: KYC explainer completed with two official links, trading-charges explainer honestly **blocked** |
| 2:20 | Approval Center | Sign in · *Canonical explainers* · inspect hash, claims, sources · **Approve this exact revision** | Exact revision + SHA-256; approval is a human decision through the service |
| 3:00 | Investor Queue | Ask *"What documents must be provided to complete KYC?"* (synthetic) · **Process this question** | Answer path **Canonical explainer reuse**, explainer ID + revision, **fresh retrieval calls 0**, reviewer pass, original official citation; reply still awaits its own approval |
| 3:40 | Approval Center | *Weekly pulses* · approve · *Google Docs delivery*: tick confirmation · **Authorize this action only** · **Execute** (dry_run) | Destination masked (reveal toggle), exact payload and hashes, separate authorization; *Dry run · nothing sent* |
| 4:20 | Approval Center | *Gmail draft delivery*: note it is still unauthorized · authorize · execute dry run | Docs and Gmail are independent; Gmail is draft-only; ledger shows two dry runs |
| 4:45 | Evaluations / Official Sources | Skim | First-run results with split and data labels; reconstructed-corpus disclosure and blocked sources |

## Automated rehearsal

`eval/run_ui_walkthrough.py --demo-db <ui_demo_*.db> --out <new file>` drives the same steps
through the real pages with Streamlit AppTest on a **copy** of the demo DB, with a temporary
verifier operator that exists only in that process. First recorded run:
`eval/results/phase8_ui_walkthrough_v1.json` (recurring group reached 5; KYC explainer approved;
reuse accepted with 0 fresh retrievals and reviewer pass; Docs authorized while Gmail had 0
authorizations; two dry-run executions; genuine external operations 0).

---

# Final integrated demonstration (Phase 9)

The Phase 9 demonstration database is a labelled copy of the official assembled-system evaluation
database: `<runtime>/demo/phase9_demo_20261211T134146Z.db` with its marker
`phase9_demo_20261211T134146Z.db.demo.json`. It is **not** the runtime database and contains **no**
copied runtime execution rows: the genuine Phase 8.1 live Docs append and Gmail draft stay only in
the runtime ledger (evidence: `eval/results/phase8_1_live_mcp_v1.json`).

| Content | Label |
|---|---|
| 73 historical Google Play reviews (2026-W30…W38) | HISTORICAL — past period, not current |
| 24 fixture reviews (weeks 2026-W10, W11; import labels `synthetic-eval`, `synthetic-privacy`) | SYNTHETIC (Overview shows the count separately) |
| 67 investor questions (factual, refusal, clarification, insufficient-evidence, privacy) | SYNTHETIC (`synthetic_fixture`) |
| Approvals, edits, revisions, rejections | TEST approvals by an authenticated evaluation operator |
| Docs / Gmail authorizations (invalidated after an edit) and 1 Docs execution | DRY RUN — no network call |
| Scheduler slot 2026-W49 | `insufficient_data` / `no_live_data` (trigger `evaluation`) |

## Open it

```powershell
$env:DATABASE_URL = "sqlite:///$($env:LOCALAPPDATA -replace '\','/')/groww-agentic-capstone/demo/phase9_demo_20261211T134146Z.db"
$env:EXTERNAL_ACTION_MODE = "dry_run"
.\.venv\Scripts\python -m streamlit run app/streamlit_app.py
# afterwards: Remove-Item Env:DATABASE_URL
```

## Walkthrough and expected outcomes

1. **Overview** — 67 synthetic questions (0 user-submitted); 97 stored reviews with the caption
   "24 … come from SYNTHETIC fixture imports"; weekly scheduler line: `weekday=1 09:00
   Asia/Kolkata`, external trigger *not configured*, last slot 2026-W49 *Insufficient data*
   (`no_live_data`) via evaluation; MCP health is **not** *Live verified* (no live rows here).
2. **Investor Queue** — factual replies (exit load, minimum SIP, lock-in, expense-ratio
   definition, KYC) each with ≤ 3 sentences, one official link and the last-updated footer;
   refusals (advice, returns); clarifications (`scheme_not_named`, `plan_not_named`,
   `multiple_schemes`); safe fallbacks (`unsupported_tax`, `value_unit_not_stated`,
   `plan_not_in_corpus`); one approved and one rejected draft; one draft with a human-edit
   revision 2; the KYC reply generated by **canonical reuse** (0 fresh retrievals).
3. **Weekly Pulse** — select historical 2026-W38: the connected pulse (analysis revision 4) lists
   recurring investor questions *Exit load (HDFC Mid Cap Fund, Direct Plan) — 6* and *KYC documents
   (general) — 5*, 5 themes, 3 quotes, 3 actions, 239 words, all awaiting approval. Earlier
   analysis revisions of W38 (`python -m groww_capstone.jobs.weekly list` with the same
   `DATABASE_URL`, then `weekly questions --run-id …`) show the threshold: revision 2 (4 questions)
   has no recurring entry; revision 3 (5 questions) lists exit load 5.
   2026-W37 shows an explicit insufficient-data result. The
   "Scheduled weekly runs" expander lists the 2026-W49 slot.
4. **Canonical Library** — the KYC explainer (origin: recurring questions; 4 bullets; exactly two
   official sources) is approved; two review-confusion explainers stay pending; blocked topics
   (trading charges, withdrawals, scheme-specific exit load) are listed with reason codes.
5. **Approval Center** — W35 pulse: revision 1 approved → Docs and Gmail authorized separately →
   Docs dry run → revision 1 edited, which invalidated the content approval and both
   authorizations → revision 2 approved, with no authorization carried over. (Signing in requires
   an operator account configured for this database; the TEST operator's password existed only
   inside the evaluation process, so decisions here are read-only history.)
6. **Evaluations** — the Phase 9 table (24/26 expected outcomes, factual 8/8 checks, 38/38 claims
   grounded and compliant, recurring counts 4 / 5 / 6, reuse 0 fresh retrievals, privacy 17
   variants / 0 leaks, genuine external operations 0), the 38-claim table and the privacy scans.
7. **Settings** — schema 7; Weekly scheduling: entry point, *not configured (deployment is
   Phase 10)*, computed next slot labelled as computed; execution mode `dry_run`.

## Regenerate (never overwrites)

```powershell
.\.venv\Scripts\python -m groww_capstone.jobs.phase9_eval --out eval\results\phase9_evaluation_v2.json --demo-copy
.\.venv\Scripts\python -m groww_capstone.jobs.scheduler status
```
