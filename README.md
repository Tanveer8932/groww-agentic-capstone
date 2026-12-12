# Groww Support Intelligence — Agentic RAG capstone

A privacy-first, human-approved multi-agent system with two connected loops: an **investor
response loop** (Agentic RAG over official mutual-fund sources) and a **weekly review feedback
loop** (Google Play reviews → weekly product pulse), linked in both directions.

> **Independent educational capstone prototype.** It is not operated, endorsed or deployed by
> Groww. It is not production software, gives no investment advice, and does not claim perfect
> compliance or universal PII detection.

| | |
|---|---|
| Repository | https://github.com/Tanveer8932/groww-agentic-capstone |
| Deployed demo | https://groww-agentic-capstone-production.up.railway.app/ (sign-in required; `evaluator` credentials shared privately) — [Deployment status](#deployment-status) |
| Submission package | [docs/submission.md](docs/submission.md) · demo script [docs/demo-script.md](docs/demo-script.md) |
| Evaluation report | [docs/EVALS_REPORT.md](docs/EVALS_REPORT.md) (Golden Dataset, Adversarial Tests, scores) |
| Source manifest | [docs/SOURCE_MANIFEST.md](docs/SOURCE_MANIFEST.md) (44 registered, 38 verified and indexed official URLs) |
| Submission deadline | 2026-12-20 23:59 IST |

## 1. Problem

Support and product teams see two streams of customer signal that never meet. Support re-answers
the same mutual-fund questions ("What is the exit load…?", "How do I complete KYC?") from scratch;
product writes weekly review summaries without knowing which questions keep arriving; and nobody
has a reusable, approved explanation when a confusion recurs. Free-text channels also carry PAN,
Aadhaar, phone numbers and OTPs, and uncontrolled LLM drafting can invent numbers or slip into
investment advice. Full statement: [docs/problemStatement.md](docs/problemStatement.md).

## 2. Solution

| Loop | What it does | Stops at |
|---|---|---|
| **Investor response** | Sanitize question → classify (factual / advice / comparison / clarification) → reuse an approved canonical explainer **or** plan retrieval over official sources, grade evidence, retry ≤ 2 → draft ≤ 3 sentences with exactly 1 official citation and a last-updated footer → independent compliance review | Human approval of each reply |
| **Weekly feedback** | Select an IST week of privacy-sanitized reviews → ≤ 5 themes, top 3 → exactly 3 verbatim quotes → exactly 3 action ideas → recurring investor questions (≥ 5 / week) → canonical explainer proposal → independent reviewer (≤ 250 words) | Human approval, then **separate** authorizations for a Google Docs append and a Gmail **draft** |

**Bidirectional link.** Direction A: questions asked ≥ 5 times in a week appear in that week's
pulse with their counts. Direction B: an approved canonical explainer is reused by the investor
loop with its original official sources and **zero fresh retrieval calls**.

## 3. Architecture

```mermaid
flowchart LR
    Q[Investor question] --> PG1[Privacy guard]
    PG1 --> CL[Orchestrator / classifier]
    CL -- advice / comparison / returns --> REF[Compliant refusal + educational link]
    CL -- ambiguous --> CLAR[Clarification]
    CL -- factual --> CR{Approved canonical<br/>explainer applies?}
    CR -- yes: 0 retrievals --> DR[Drafter]
    CR -- no --> RAG[Agentic RAG: plan → hybrid retrieve<br/>BM25 + FastEmbed → grade → retry ≤2]
    RAG -- sufficient --> DR
    RAG -- insufficient --> FB[Fallback naming sources searched]
    DR --> REV[Independent compliance reviewer]
    REV --> AQ[(Approval queue)]

    R[Play Store reviews<br/>CSV import] --> PG2[Privacy guard] --> WK[Weekly graph: themes → quotes →<br/>actions → recurring questions → explainer]
    QDB[(Questions per IST week)] -- "≥5 equivalent (A)" --> WK
    WK --> WR[Weekly reviewer] --> AQ
    AQ --> HUM{{Human operator}}
    HUM -- approve explainer --> LIB[(Canonical library)] -- "reuse (B)" --> CR
    HUM -- separate Docs / Gmail authorization --> GW[Delivery gateway + ledger]
    GW -- dry run / live --> MCP[Existing MCP service:<br/>Docs append, Gmail draft]
    CRON[supercronic hourly → scheduler tick] --> WK
```

Detail: [docs/architecture.md](docs/architecture.md) · [docs/agentic-rag.md](docs/agentic-rag.md)
· [docs/bidirectional-integration.md](docs/bidirectional-integration.md).

## 4. Technology stack

Python 3.12 · Streamlit 1.68 (eight-page dashboard) · LangGraph 1.2 (bounded graphs, recursion
limits) · Groq structured output (`openai/gpt-oss-120b`, optional; deterministic agents by default)
· FastEmbed `BAAI/bge-small-en-v1.5` + BM25 hybrid retrieval over a NumPy index · Pydantic v2 /
pydantic-settings · SQLite (schema v7, checksummed migrations, DB-enforced approval invariants)
behind a repository layer · httpx JSON-RPC client for the existing Google Workspace MCP server ·
pytest · Docker + supercronic on Railway.

## 5. Agent responsibilities

LLM agents only **propose**; deterministic code **decides** (compliance, citation, length, privacy).

| Agent | Proposes | Deterministic checks that decide |
|---|---|---|
| Orchestrator / classifier | Intent, scheme hint | Rule-first refusal patterns; enum labels |
| Retrieval planner | Sub-queries, source categories, scheme filter | Registry-only sources; retry budget |
| Evidence grader | Relevance | Score thresholds, scheme match, fact present, source verified and fresh |
| Drafter | ≤ 3 sentences, 1 citation | Sentence count, one allowlisted citation, every number present in the cited chunk |
| Compliance reviewer | Second-opinion flags | Advice/comparison/returns patterns, PII guard, citation validation |
| Theme Clustering | Themes and assignments | Known review IDs, ≤ 5 themes, counts from persisted assignments |
| Weekly Pulse (actions) | 3 action ideas | Exactly 3, tied to top themes, no numbers/advice |
| Quote selector | — | Verbatim substring of a quote-eligible review |
| Canonical Explainer | ≤ 6 extractive bullets | Exactly 2 verified official links, claim evidence, scheme/plan identity |

## 6. Official-source RAG, planning and grading

* Only explicitly registered official URLs (exact host + path + query) may be cited:
  [sources/registry.yaml](sources/registry.yaml) — 44 sources (HDFC scheme pages, linked KIMs,
  HDFC glossary, AMFI incl. its *Mutual Funds Sahi Hai* investor-education site, SEBI); robots.txt
  honoured; no access-control bypass. Full list: [docs/SOURCE_MANIFEST.md](docs/SOURCE_MANIFEST.md).
* The corpus is a **reconstructed** official corpus, not the original assignment URL list
  (requirement IR-05 is therefore *Partial*). **38/44 sources verified and indexed (184 chunks)**
  after the Phase 11 expansion (was 10/16, 85 chunks); HDFC KIM PDFs are blocked by the host's
  robots policy and one SEBI link page has no factual text — both reported as such. General
  educational pages never override scheme facts: scheme questions retrieve only that scheme's pages.
* Retrieval: plan → hybrid BM25 + dense → evidence sufficiency grading → bounded retries
  (`MAX_RETRIEVAL_RETRIES=2`) → grounded draft or explicit fallback.

## 7. Compliance, privacy and human approval

* Privacy guards run before question/review persistence, agent state, LLM requests, logging, MCP
  payloads and human edits; detections expose categories and counts only. No raw review or
  question store.
* Investor replies: ≤ 3 sentences, exactly 1 official citation, last-updated footer, no advice,
  recommendations, comparisons or return calculations.
* Approval binds the exact revision and SHA-256; any edit creates a new revision and invalidates
  earlier approvals (DB triggers). **Content approval ≠ external action**: Google Docs append and
  Gmail draft each need their own authorization bound to payload hash and destination fingerprint;
  every execution has a unique ID and a second execution is refused. `gmail_send_email` is never
  used. Details: [docs/human-approval.md](docs/human-approval.md), [docs/security.md](docs/security.md).

## 8. MCP integration

The system calls the **existing** Google Workspace MCP service (separate deployment, reused, not
rebuilt) through `delivery.gateway.DeliveryGateway` only: tools `google_docs_append_content` and
`gmail_create_draft`. Modes: `disabled` (default) · `dry_run` (no network) · `live` (operator
shell only, per-action authorization). See [docs/mcp-integration.md](docs/mcp-integration.md).

## 9. Weekly scheduler

`python -m groww_capstone.jobs.scheduler tick` — idempotent; resolves the most recent due slot
(default **Monday 09:00 Asia/Kolkata**), targets the previous complete IST week, claims a unique
`scheduler_runs` row (`BEGIN IMMEDIATE`), refuses duplicates, recovers expired leases, uses **live
reviews only** (never substitutes historical data) and returns explicit `insufficient_data`
outcomes. It never approves, authorizes or executes. In the deployment, supercronic triggers it
hourly inside the dashboard container (shared SQLite volume). [docs/scheduling.md](docs/scheduling.md)

## 10. Evaluation results (actual recorded evidence)

| Evidence | Result | Kind | File |
|---|---|---|---|
| Offline test suite | 891 passed, 0 failed, 0 skipped (Phase 11 run, 2026-12-12; Phase 10: 836 passed) | Automated tests | `pytest` |
| **Phase 11** assembled golden set re-run (expanded corpus, routing fix) | **26/26** outcomes as expected (Phase 9 first run 24/26); 38/38 claims grounded; 0 leaks | Deterministic evaluation | `eval/results/phase11_assembled_v1.json` |
| **Phase 11** expanded-corpus golden set (27, new) | 21/27 first run → 23/27 post-fix | Deterministic evaluation | `eval/results/phase11_evaluation_v1*.json` |
| **Phase 11** adversarial suite (injection, advice, comparisons, projections, fabricated citations, attribution, conflicting evidence, PII, approval bypass, unauthorized writes, duplicate execution) | 52/58 first run → 59/59 post-fix | Deterministic evaluation (+1 mocked live execution) | same |
| Investor questions (26, synthetic, pre-written) | 26/26 accounted for; **24/26** routed as expected; 8/8 factual replies pass every format/citation/footer/reviewer check | Deterministic evaluation | `eval/results/phase9_evaluation_v1.json` |
| Claim grounding | 38/38 claim checks grounded and compliant (37 unique claims; 15 source-, 23 review-grounded) | Deterministic evaluation | same |
| Privacy | 17 fictional sensitive variants across 8 categories, **0 detected leaks** at every inspected boundary | Deterministic evaluation | same |
| Edit isolation | All isolation assertions held (state diffs) | Deterministic evaluation | same |
| Bidirectional A / B | Count 4 → 5 → 6 enters pulse at 5; canonical reuse with **0 fresh retrievals** | Synthetic demonstration | same |
| Weekly pulses | W35 / W38 completed, W37 `insufficient_data` (9 < 10 reviews) | Historical reviews (not current) | same |
| Scheduler | 22 scheduler tests; Phase 10 container: fresh-slot claim → `insufficient_data/no_live_data`, duplicate refused, restart persistence | Automated tests + controlled manual trigger | `docs/phase10-deployment.md` |
| Live Groq | Post-fix retest: 17 requests, 14 structured outputs accepted, 0 provider errors | **Genuine live integration** | `eval/results/phase8_1_live_llm_smoke_retest_v1.json` |
| Live MCP | 1 Google Docs append (1621 chars, after 3 `GOOGLE_TOKEN_REFRESH_FAILED` attempts) + 1 Gmail draft (never sent), each separately authorized | **Genuine live integration** | `eval/results/phase8_1_live_mcp_v1.json` |
| Approval workflow | Approve / edit / reject / separate authorization / dry-run execution | Dry-run delivery + mocked MCP in tests | `eval/results/phase7_approval_demo_v1.json` |

Full report: **[docs/EVALS_REPORT.md](docs/EVALS_REPORT.md)** (Phase 9 detail: [docs/phase9-evaluation.md](docs/phase9-evaluation.md)). Requirements coverage:
[docs/requirements-matrix.md](docs/requirements-matrix.md).

## 11. Local setup (Windows)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev,rag]"
Copy-Item .env.example .env                                   # placeholders only
.\.venv\Scripts\python -m pytest                              # offline, no keys
.\.venv\Scripts\python -m groww_capstone.jobs.init_db
.\.venv\Scripts\python -m groww_capstone.jobs.sources ingest  # registered official pages (network)
.\.venv\Scripts\python -m groww_capstone.jobs.index build      # downloads BGE-small once
.\.venv\Scripts\python -m groww_capstone.jobs.approvals hash-password   # → OPERATOR_ACCOUNTS
.\.venv\Scripts\python -m streamlit run app/streamlit_app.py
```

Runtime data lives outside the checkout (`%LOCALAPPDATA%\groww-agentic-capstone`). To view the
labelled demonstration data locally instead, point `DATABASE_URL` at a copy of
`deploy/seed/demo/phase9_demo.db`. All commands: [CLAUDE.md §7](CLAUDE.md).

### Environment variables (see [.env.example](.env.example))

| Group | Variables |
|---|---|
| App | `APP_ENV`, `APP_ACCESS_MODE` (`open` locally / `operator` deployed), `RUNTIME_DATA_DIR`, `DATABASE_URL`, `LOG_LEVEL` |
| LLM (optional) | `GROQ_API_KEY`, `LLM_MODEL`, `RAG_USE_LLM`, `WEEKLY_USE_LLM`, request/token budgets |
| Retrieval | `EMBEDDING_MODEL`, `RETRIEVAL_TOP_K`, `RETRIEVAL_MIN_SCORE`, `MAX_RETRIEVAL_RETRIES` |
| Reviews / schedule | `REVIEW_MODE`, `MIN_REVIEWS_FOR_PULSE`, `LIVE_DATA_MAX_AGE_DAYS`, `WEEKLY_SCHEDULE_*` |
| External actions | `EXTERNAL_ACTION_MODE` (`disabled`/`dry_run`/`live`), `MCP_ENDPOINT`, `MCP_BEARER_TOKEN`, `GOOGLE_DOCS_DOCUMENT_ID`, `GMAIL_DRAFT_RECIPIENTS` |
| Approval | `OPERATOR_ACCOUNTS` (PBKDF2 hashes only), session TTL, lockout, approval TTLs |

## 12. Deployment

One Railway service from the repository `Dockerfile`: Streamlit + supercronic in one container,
persistent volume at `/data`, health check `/_stcore/health`, whole-app operator sign-in,
`EXTERNAL_ACTION_MODE=dry_run`, no LLM or MCP secrets. Measured: 1.22 GB image, 329 MB peak memory
under a 512 MB cap. Steps, variables, evaluator access and credential rotation:
[deploy/README.md](deploy/README.md). Verification record: [docs/phase10-deployment.md](docs/phase10-deployment.md).

### Deployment status

**Live:** https://groww-agentic-capstone-production.up.railway.app/ — verified 2026-12-11 from
outside: HTTPS 200, `/_stcore/health` → `ok`, sign-in gate shown before any data, wrong password
refused, `evaluator` sign-in, all 8 pages rendered with 0 exceptions / 0 errors, knowledge index 85
chunks with manifest integrity verified, schema v7, `dry_run`
(`eval/results/phase10_deployed_smoke_v1.json`, `…_v2.json`). Not verifiable from outside: that
supercronic has fired on Railway, and volume persistence across a Railway restart (both verified
in the local container only). The initial "application failed to respond" was a Railway domain
target port (8501) that did not match the injected `PORT` (8080); see
[deploy/README.md](deploy/README.md#troubleshooting-application-failed-to-respond-while-the-deploy-log-shows-streamlit-running).
Full record: [docs/phase10-deployment.md](docs/phase10-deployment.md).

**Phase 11 hosted check (2026-12-12):** migration applied on Railway — 184 chunks, 38/44 sources verified, existing demo data unchanged, 8/8 pages with 0 exceptions, scheduler readiness from evidence; a synthetic marker question survived the redeploy of `0d89f6e` (`eval/results/phase11_deployed_smoke_v*.json`).

**Phase 11 update:** the corpus on the existing volume is upgraded by a versioned, non-destructive
migration (`python -m groww_capstone.jobs.corpus_migrate`, plan `deploy/corpus/corpus_v2.json`,
pinned content hashes, backups, automatic index restore on failure, no-op once applied). Verified in
Docker on a real Phase 10 volume: 85 → 184 chunks, 355 MiB peak under 512 MiB, restart
`already_applied`, 37/40 tables byte-identical and source tables append-only. Hosted verification:
[docs/phase10-deployment.md](docs/phase10-deployment.md#phase-11--corpus-migration-resources-and-pending-acceptance-checks).

## 13. Demo walkthrough

Five-minute script with exact narration, pages and questions: [docs/demo-script.md](docs/demo-script.md).
The deployed demo uses the isolated Phase 9 demonstration database: historical reviews (labelled
historical), **synthetic** investor questions and review fixtures, **test** operator approvals and
**dry-run** execution records. Genuine live Groq/MCP evidence is shown separately from
`eval/results/`, never copied into the demo database.

## 14. Known limitations

* The two Phase 9 routing limitations (return comparison, SIP growth projection) are fixed in
  Phase 11 (Phase 9 results kept as the official first run). Remaining expanded-corpus misses
  (safe fallbacks or a less responsive sentence): x04, x10, x13, x18 — see
  [docs/EVALS_REPORT.md §14](docs/EVALS_REPORT.md#14-known-failures-and-limitations). A weather
  question is refused with an imprecise reason code.
* Reconstructed official corpus (IR-05 Partial); HDFC KIM PDFs blocked by robots policy; corpus
  snapshots are from 2026-12-06 and are not refreshed in the deployment.
* Question grouping holdout: 2 incorrect splits of 6 positives (0 incorrect merges).
* Agents run deterministically in the deployment (no LLM key); live Groq was verified locally.
* Live MCP was verified once per tool; the deployment uses dry-run only. Exposed OAuth/MCP
  credentials from troubleshooting must be rotated before any further live use.
* Railway Free: the service sleeps when idle, so the hourly trigger cannot fire while asleep
  (catch-up after wake); no genuine scheduled weekly slot has fired before the deadline. No live
  Play Store reviews exist in the demo, so scheduled runs end in `insufficient_data`.
* `deploy/seed/` contains sanitized extracts of the original 10 official pages. All rights stay
  with their publishers, and no reuse licence was established. See
  [deploy/SEED_NOTICE.md](deploy/SEED_NOTICE.md).
* SQLite on a single volume (one replica). PostgreSQL is designed for but not implemented.
* Fixed in Phase 11: the Settings/Overview *Weekly scheduler* readiness row is now derived from
  `scheduler_runs` evidence (genuine scheduled run vs manual tick vs fixtures); it was a stale
  Phase 8 label. **As of submission (2026-12-12) no genuine scheduled weekly execution has
  occurred.** The first configured slot is Monday 2026-12-14 09:00 IST. Manual, test and
  evaluation ticks are not scheduled executions and are not counted as such.
* Rotate the `evaluator` password after grading.
* Privacy detection is pattern-based; it is not universal PII detection.

## Documentation index

[problem](docs/problemStatement.md) · [architecture](docs/architecture.md) ·
[requirements matrix](docs/requirements-matrix.md) · [security](docs/security.md) ·
[source registry](docs/source-registry.md) · [corpus coverage](docs/corpus-coverage.md) ·
[agentic RAG](docs/agentic-rag.md) · [investor loop](docs/investor-response-loop.md) ·
[weekly loop](docs/weekly-feedback-loop.md) · [canonical explainers](docs/canonical-explainers.md)
· [bidirectional](docs/bidirectional-integration.md) · [human approval](docs/human-approval.md) ·
[MCP](docs/mcp-integration.md) · [live setup](docs/live-integration-setup.md) ·
[scheduling](docs/scheduling.md) · [UI guide](docs/ui-guide.md) · [Phase 9 evaluation](docs/phase9-evaluation.md)
· [deployment](deploy/README.md) · [reuse inventory](docs/reuse-inventory.md)
