# CLAUDE.md — groww-agentic-capstone

Guidance for Claude Code and human contributors working in this repository.

## 1. Objective

Build a privacy-first, human-approved agentic system for Groww with two connected loops:

1. **Investor response loop** — investor questions about mutual fund schemes are classified, answered
   from **official sources only** through Agentic RAG, independently reviewed for grounding and
   compliance, and held for human approval.
2. **Weekly feedback loop** — Google Play reviews become a weekly pulse (≤ 5 themes, top 3, exactly 3
   verbatim privacy-safe quotes, exactly 3 action ideas, ≤ 250 words), held for human approval before
   any Google Docs append or Gmail draft.

The loops are **bidirectional**: questions repeated ≥ 5 times in a week appear in the pulse
(direction 1), and approved canonical explainers from the weekly loop are reused by the investor loop
with their original official sources (direction 2).

Submission deadline: **2026-12-20 23:59 IST** (updated in Phase 11; originally 2026-12-11).

## 2. Reference repositories (READ-ONLY)

All four live next to this project in `..` (the `Groww-Capstone-Workspace` folder). **Never modify,
commit to, install into, or run write commands inside them.**

| Folder | Used for |
|---|---|
| `../groww-review-agent/` | Privacy rules, CSV import, dedupe, themes/quotes/actions, MCP client and ledger patterns |
| `../Nutrition Assistant/` | FastEmbed + BM25 + NumPy hybrid retrieval and citation-check patterns (pattern only) |
| `../dubai-ai-travel-planner/` | LangGraph typed state, bounded loops, checkpointing, SQLite migration patterns (pattern only) |
| `../mcp-server-4/` | The Google Workspace MCP service we call (Docs append, Gmail draft) |

Every adapted module is recorded in [docs/reuse-inventory.md](docs/reuse-inventory.md). Never copy
`.git`, `.env`, tokens, databases, logs, virtual environments, `node_modules`, build output, raw review
stores, or Nutrition/Dubai business logic.

## 3. Mandatory architecture constraints

- Stack: Python 3.12, Streamlit, LangGraph, Groq (structured output), FastEmbed, BM25 + dense hybrid
  retrieval, NumPy vector index, Pydantic v2, pydantic-settings, SQLite (dev/test) behind a repository
  abstraction that permits PostgreSQL in production, the existing MCP service, pytest, external
  scheduling.
- **Not allowed:** CrewAI, Angular, FastAPI, ChromaDB, or other frameworks without a documented reason.
- Deterministic validation decides; LLM agents only propose. Compliance, citation, length, and privacy
  rules are code, not prompts.
- Every retrieval loop is bounded (`MAX_RETRIEVAL_RETRIES`) and every graph has a recursion limit.
- Scheduling is external: an idempotent tick (`jobs.scheduler tick`) run by a cron process that
  shares the dashboard's SQLite volume (GitHub Actions cannot reach that volume; a separate Railway
  cron service needs PostgreSQL first). No in-process scheduler inside Streamlit.
- The runtime data directory (SQLite DB, indexes, logs) lives **outside OneDrive** by default
  (see `config.default_runtime_data_dir`). OneDrive sync can lock SQLite files.

## 4. Privacy and financial compliance invariants

1. No raw review store, raw question store, unredacted quarantine, or raw-input cache. Ever.
2. Privacy guards (`groww_capstone.privacy.guards`) run before: question persistence, review
   persistence, agent state creation, LLM requests, logging, MCP payload execution, and accepting human
   edits.
3. Sensitive values (PAN, Aadhaar, bank account, card, OTP/PIN codes, phone, email, UPI, demat/client
   IDs) never appear in the DB, logs, exceptions, agent state, prompts, or MCP payloads.
4. Detection results expose categories and counts only — never the matched value.
5. When content cannot be classified safely, reject it. Never claim universal PII detection.
6. Investor replies: ≤ 3 sentences, exactly 1 official citation, last-updated footer. No investment
   advice, recommendations, comparisons, or return calculations.
7. Only explicitly approved official source URLs (exact host + approved path + exact query) may be
   cited. The current corpus is a **reconstructed** official corpus — never label it
   assignment-provided (IR-05 stays partial).
8. **Never fabricate** URLs, source content, NAVs, expense ratios, exit loads, fund facts, reviews,
   quotes, citations, test results, or evaluation results. If evidence is missing, say so.
9. Historical review data is always labelled historical. Never present it as current.
10. Investor question fixtures are labelled **synthetic**.

## 5. Human approval invariants

- Content approval ≠ external action authorization. Each external action (Docs append, Gmail draft)
  needs its own authorization bound to: action type, target object, content revision, content
  SHA-256, exact destination fingerprint, approver, and timestamp.
- Any edit creates a new revision and invalidates earlier approvals (enforced by DB triggers).
- Approval binding columns are immutable (DB trigger).
- Every execution has a unique execution ID; a second execution of the same authorization is refused
  (DB unique constraints).
- Draft generation is never external execution. External actions default to `disabled`.
- `gmail_send_email` is never allowed.
- Phase 7: decisions only through `approvals.service.ApprovalService` with an `AuthenticatedOperator`
  (server-side session); never accept a client-supplied identity or status. Action authorizations
  also bind the payload SHA-256 and package manifest; only `delivery.gateway.DeliveryGateway` calls
  MCP tools; `tools/call` is never retried; `outcome_unknown` needs operator reconciliation.
  `test-operator:` approvals exist only in temporary/evaluation databases; production refuses them.

## 6. Coding conventions

- `src/` layout, package `groww_capstone`. Type hints everywhere; Pydantic v2 models at every boundary.
- Free-text model fields use `SafeText` (rejects detectable PII at construction).
- Logging only through `groww_capstone.logging.log_event(logger, "event.name", **allowlisted_fields)`.
  Never log raw content, prompts, model output, or exception messages from third-party libraries.
- Raise `groww_capstone.errors.AppError` subclasses; their `str()` is a safe public message.
- SQL: parameterized queries only, explicit transactions via `Database.transaction()`.
- Times: store UTC; report and compute weeks in Asia/Kolkata (`groww_capstone.timeutils`).
- Modules for future phases contain only a docstring that says so. No fake implementations.
- Weekly loop: LLM agents only when `WEEKLY_USE_LLM=true` and a key exists; evaluation reruns of
  known items go to new result files (official first-run files are never overwritten).
- Phase 6: question grouping never relies on embedding similarity alone (exact partition +
  qualifiers first); only sanitized text is embedded and embeddings are never persisted. Canonical
  reuse requires a content approval bound to the exact explainer revision and SHA-256; production
  refuses `isolated-fixture:` approvers; approval fixtures only in temporary/evaluation databases.
  Never mark a production explainer approved by hand.
- Phase 8 UI: pages live in `app/views/` and call existing services only; read-only queries go in
  `groww_capstone.ui.readmodels`. Render untrusted text with `ui.components.plain`/`plain_block` or
  `md_escape`; never `unsafe_allow_html` except the constant stylesheet. Never show a green or
  "verified" state because an environment variable exists. No hard-coded metrics. Label historical,
  synthetic, mocked and dry-run data. Demonstrations use an isolated DB (`jobs.ui_demo`), never the
  runtime DB, and never auto-approve.
- Phase 8.1 LLM: the client always sends `llm.schema.provider_schema(...)` (Groq strict mode needs
  every property required + `additionalProperties: false`); never relax the local Pydantic model
  to fit the provider. Classify provider failures only via `ProviderFailure` (never message text).
  Reasoning tokens count toward `max_completion_tokens`; size per-call budgets accordingly.
- Phase 8.1 closure: the dashboard's MCP health is *Live verified* only from persisted ledger
  evidence (`ui.readmodels.live_mcp_evidence`: `external_executions` rows with `mode='live'` and
  `status='succeeded'` for both Docs append and Gmail draft); never from configuration or a
  results file. Groq has no persisted verification record and stays *Configured · not verified*.
  The configured `EXTERNAL_ACTION_MODE` stays `dry_run`; live writes are run by the operator from
  their own shell with per-action authorization. Live MCP evidence: `eval/results/phase8_1_live_mcp_v1.json`.
- Phase 9 scheduling: one mechanism only — `scheduling.weekly.WeeklyScheduler.tick` run by an
  external trigger in the dashboard's container (shared SQLite volume). Live reviews only; never
  substitute historical data; slot claims via `scheduler_runs` UNIQUE + `BEGIN IMMEDIATE`; the
  tick never approves, authorizes or executes. `WEEKLY_SCHEDULE_PLATFORM` is a declaration and is
  never shown as verified; only `scheduler_runs` rows with `trigger_source='scheduler'` count as
  scheduled executions. A current source revision is ordered by `current_revision_order`
  (last check time, then fetch-attempt order, then revision) — never by timestamp alone.
- Phase 10 deployment: one container (Streamlit + supercronic) on one `/data` volume; startup seeds only
  missing files and never overwrites a DB; `DATABASE_URL` is the labelled demo DB; `APP_ACCESS_MODE=operator`
  gates every page with `OPERATOR_ACCOUNTS`; `EXTERNAL_ACTION_MODE=dry_run`; no LLM/MCP secrets in the
  deployment. Sanitized evidence in `eval/results/*.json` and `deploy/seed/` is committed deliberately
  (`.gitignore` exceptions); everything else in those patterns stays ignored. Railway's public-domain
  target port must equal the injected `PORT` (8080 here), not the Dockerfile's `EXPOSE 8501`. Hosted
  smoke tests sign in at most once per run (5 failures / 15 min lock the account); never reset the
  deployed volume or DB.
- Phase 11: official corpus = 44 registered / 38 verified sources (AMFI *Mutual Funds Sahi Hai*
  pages and HDFC glossary added as `additional_educational`, never scheme values). The hosted
  volume is upgraded only by `jobs.corpus_migrate` with a pinned plan (`deploy/corpus/*.json`, URLs
  + content hashes, **no source text** — AMFI pages are "All Rights Reserved"); never commit new
  full-text snapshots; a published plan is never rewritten (new plan id instead). Scored evaluations
  must run with `RAG_USE_LLM=false WEEKLY_USE_LLM=false` (the local `.env` enables live Groq);
  `jobs.phase11_eval` refuses to start otherwise. Router changes are minimal regex rules in
  `rag/scope.py` / `rag/topics.py`, each with controls in `tests/unit/test_phase11_*`.
  `docs/SOURCE_MANIFEST.md` and `docs/EVALS_REPORT.md` are generated
  (`eval/make_source_manifest.py`, `eval/make_evals_report.py`) — never hand-edit their numbers.
- Phase 9 evaluation: `jobs.phase9_eval` uses only production services on an isolated eval DB;
  approvals by an authenticated `test-operator:`; dry-run delivery only (no mocked-live rows in
  demo DBs, so ledger-derived *Live verified* can never come from them). Official file
  `eval/results/phase9_evaluation_v1.json` is never overwritten; reruns go to new files.

## 7. Testing commands

```powershell
.\.venv\Scripts\python -m pytest                      # all offline tests (no network, no keys)
.\.venv\Scripts\python -m pytest tests/unit           # unit only
.\.venv\Scripts\python -m pytest tests/integration    # integration only
.\.venv\Scripts\python -m groww_capstone.jobs.init_db           # create/migrate the runtime DB
.\.venv\Scripts\python -m groww_capstone.jobs.import_reviews --csv <path> --dataset historical
.\.venv\Scripts\python -m streamlit run app/streamlit_app.py
# Phase 3: official corpus and Agentic RAG
.\.venv\Scripts\python -m groww_capstone.jobs.sources validate|ingest|status|coverage|verify-snapshots
.\.venv\Scripts\python -m groww_capstone.jobs.index build|verify|diagnose --query "..."
.\.venv\Scripts\python -m groww_capstone.jobs.rag_smoke --builtin
.\.venv\Scripts\python eval\run_retrieval_eval.py
# Phase 4: investor queue (offline; every draft awaits human review)
.\.venv\Scripts\python -m groww_capstone.jobs.investor_queue submit|process|process-pending|list|show-draft|findings|trace|eligible|smoke
.\.venv\Scripts\python -m groww_capstone.jobs.remediate_review_ids [--apply]   # audit stored review IDs
.\.venv\Scripts\python -m groww_capstone.jobs.live_llm_smoke [--confirm-live]  # live Groq: opt-in only
.\.venv\Scripts\python eval\run_investor_eval.py [--out <new file>]   # never overwrite official first-run results
# Phase 5: weekly loop (offline; stops at the approval gate; nothing delivered)
.\.venv\Scripts\python -m groww_capstone.jobs.weekly import|run|list|show-pulse|themes|trace-reviews|explainer|explainers|findings|trace|preview|smoke
.\.venv\Scripts\python -m groww_capstone.jobs.weekly run --mode historical --week 2026-W35 [--rerun]
.\.venv\Scripts\python -m groww_capstone.jobs.weekly run --mode live --previous-week --trigger scheduler
.\.venv\Scripts\python eval\run_weekly_eval.py
# Phase 6: bidirectional integration (offline; synthetic questions are labelled demonstration data)
.\.venv\Scripts\python -m groww_capstone.jobs.questions analyse|groups|show --week 2026-W38 [--include-synthetic] [--store]
.\.venv\Scripts\python -m groww_capstone.jobs.weekly run --mode historical --week 2026-W38 [--include-synthetic-questions]
.\.venv\Scripts\python -m groww_capstone.jobs.weekly questions|explainer-topics --run-id wrun_...
.\.venv\Scripts\python -m groww_capstone.jobs.canonical library|eligibility|traces|history
.\.venv\Scripts\python -m groww_capstone.jobs.bidirectional_demo --week 2026-W38 --out <new results file>
.\.venv\Scripts\python eval\run_question_grouping_eval.py --dataset <pairs.yaml> --out <new file> [--calibrate]
.\.venv\Scripts\python -m groww_capstone.jobs.live_llm_smoke [--confirm-live]   # both loops; opt-in only
# Phase 7: human approval and MCP (offline by default; EXTERNAL_ACTION_MODE=disabled)
.\.venv\Scripts\python -m groww_capstone.jobs.approvals hash-password|pending|revisions|preview|approve|reject|edit-reply|edit-pulse|edit-explainer|history|withdraw|docs-preview|gmail-preview|authorize|execute|ledger|reconcile|recover-stale|mcp-smoke
.\.venv\Scripts\python -m groww_capstone.jobs.approval_demo --week 2026-W38 --out <new results file>
# Phase 8: dashboard (Groww Support Intelligence)
.\.venv\Scripts\python -m groww_capstone.jobs.ui_demo prepare --week 2026-W38   # isolated demo DB; set DATABASE_URL to it
.\.venv\Scripts\python eval\run_ui_walkthrough.py --demo-db <ui_demo_*.db> --out <new results file>
.\.venv\Scripts\python -m pytest tests/integration/test_phase8_ui.py tests/unit/test_phase8_readmodels.py
# Phase 9: weekly scheduler (external trigger only) and assembled-system evaluation
.\.venv\Scripts\python -m groww_capstone.jobs.scheduler tick [--week 2026-W49 --trigger manual]
.\.venv\Scripts\python -m groww_capstone.jobs.scheduler status|next
.\.venv\Scripts\python -m groww_capstone.jobs.phase9_eval --out <new results file> [--demo-copy]
.\.venv\Scripts\python -m pytest tests/integration/test_phase9_scheduler.py tests/integration/test_phase9_evaluation.py
# Phase 11: corpus migration, evaluations, generated reports (scored runs: LLM off)
.\.venv\Scripts\python -m groww_capstone.jobs.corpus_migrate status|apply|rollback [--plan deploy/corpus/corpus_v2.json] [--resume]
.\.venv\Scripts\python deploy\make_corpus_plan.py --out deploy\corpus\<new plan>.json --plan-id <new id>
.\.venv\Scripts\python -m groww_capstone.jobs.phase11_eval --out <new results file>
.\.venv\Scripts\python eval
un_routing_regression.py --out <new results file>
.\.venv\Scripts\python eval\make_source_manifest.py
.\.venv\Scripts\python eval\make_evals_report.py --tests "<pytest summary>"
```

`sources ingest` is the only command that touches the network (registered official pages only;
`robots.txt` honoured; no bypass of access controls). Snapshots and the index live in the runtime
directory; the only committed copy is the deployment seed `deploy/seed/` (built by
`deploy/make_seed.py`, digests in `seed_manifest.json`).

Tests run without credentials or network. Live tests (later phases) must be opt-in via markers.
Never weaken a privacy assertion to make a test pass.

## 8. Dependency management

- `pyproject.toml` is the source of truth; install with `pip install -e ".[dev]"` into `.venv`.
- Phase-specific extras pin versions verified against the reference projects. `rag` (Phase 3,
  installed: LangGraph 1.2.22, langchain-core 1.8.1, Groq SDK 1.7.0, httpx, FastEmbed 0.8.1,
  onnxruntime 1.30.0, NumPy 2.5.x; Phase 4 added pypdf 6.10.2) — `pip install -e ".[dev,rag]"`.
  `agents` (checkpoint-sqlite, mcp) is not installed: Phases 4–5 use no checkpointer (lease / run-row
  recovery instead); Phase 7 implemented a minimal MCP JSON-RPC client on httpx instead of the `mcp`
  SDK. Phases 5, 6 and 7 added no dependency. FastEmbed pins Pillow < 13 (12.3.0 installed).
- `tzdata` is required on Windows for `Asia/Kolkata`.
- No global installs, no machine-wide config changes.

## 9. Rules for modifying files

- Never edit the reference repositories.
- Never commit `.env`, tokens, DBs, raw CSVs, logs, or runtime data (see `.gitignore`).
- Keep `docs/requirements-matrix.md` status changes evidence-based (a test or a file must exist).
- Update `docs/reuse-inventory.md` whenever code is adapted from a reference project.
- Do not start the next phase without explicit instruction.
- Do not commit or push unless explicitly asked.

## 10. Phase progress

| Phase | Name | Status |
|---|---|---|
| 1 | Audit | Completed (2026-12-06) |
| 2 | Architecture and secure foundation | Completed (accepted) |
| 3 | Official source corpus and Agentic RAG | Completed (accepted as foundation; reconstructed corpus) |
| 4 | Multi-agent investor response loop | Completed (accepted; offline; live LLM pending) |
| 5 | Weekly review feedback loop | Completed (accepted; offline deterministic; live LLM pending) |
| 6 | Bidirectional loop integration | Completed (accepted as foundation with documented limitations) |
| 7 | Human approval and MCP integration | Completed (accepted for offline-tested functionality; live Groq/MCP unverified) |
| 8 | Professional dashboard, UX and interface validation | Completed (accepted; 8 pages; AppTest click-through; dry-run only; no schema change) |
| 8.1 | Live Groq and live MCP integration | Completed (accepted; Groq: strict-schema transform, safe provider error classes, corrected telemetry, live retest §2a; MCP: one live Docs append + one live Gmail draft 2026-12-10, §3b, `eval/results/phase8_1_live_mcp_v1.json`; execution UX in-flight guard; ledger-derived MCP health; 797 offline tests) |
| 9 | Scheduling and assembled-system evaluations | Completed (accepted; scheduler tick + migration 0007, no external trigger configured; `eval/results/phase9_evaluation_v1.json`; demo DB `phase9_demo_*`; flaky revision test fixed) |
| 10 | Deployment and submission | Completed 2026-12-11 (accepted with documented limitations) (Railway: https://groww-agentic-capstone-production.up.railway.app/; Dockerfile + supercronic + `/data` volume; `APP_ACCESS_MODE=operator` whole-app gate; `deploy/seed/` demo DB + index; hosted read-only smoke 8/8 pages, `eval/results/phase10_deployed_smoke_v1.json`/`_v2.json`; port fix: Railway domain target port must equal the injected `PORT` (8080); DP-01 Partial — no scheduler-triggered run yet; `docs/phase10-deployment.md`) |
| 11 | Final assignment requirements | In progress 2026-12-12 — corpus 38/44 verified (184 chunks); `docs/SOURCE_MANIFEST.md`, `docs/EVALS_REPORT.md`; routing + adversarial-gap fixes; scheduler readiness from evidence; `jobs.corpus_migrate` (Docker-verified); demo script; hosted-verified 2026-12-12 (184 chunks, 38/44, 8 pages, marker survived redeploy, `eval/results/phase11_deployed_smoke_v*.json`); final closure 2026-12-12 (edit-isolation step 1 verified, `eval/results/phase11_assembled_v2_edit_isolation.json`; `deploy/SEED_NOTICE.md`; submission today, no genuine scheduled run yet); video (operator) pending |

## 11. Prohibitions

Never fabricate claims, sources, citations, quotes, reviews, fund data, test results, or evaluation
results. Report failures and blockers as they are.
