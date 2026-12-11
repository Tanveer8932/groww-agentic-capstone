# Live Integration Setup (Groq, MCP, operators)

Live **Groq** requests have been executed (Phase 8.1, 2026-12-10, with the operator's own locally
configured key and explicit authorization; see §2a). **One real Google Docs append and one real
Gmail draft** were executed by the operator on 2026-12-10 after Google OAuth re-authentication
(Phase 8.1 closure; see §3b and `eval/results/phase8_1_live_mcp_v1.json`). Each further live action
still requires **your local configuration and your explicit, separate authorization**; the
configured mode is back to `dry_run`. No `.env` file is created or committed by this project; never
paste secrets into chat, issues, or committed files.

## 1. Operator accounts (required for any approval)

1. `python -m groww_capstone.jobs.approvals hash-password` → prompts twice, prints
   `pbkdf2_sha256$310000$<salt>$<hash>` (password ≥ 12 characters).
2. In your local, uncommitted `.env`: `OPERATOR_ACCOUNTS=<your_id>:<that hash>` (comma-separate
   several operators). Optional: `OPERATOR_SESSION_TTL_MINUTES`, `OPERATOR_LOCKOUT_THRESHOLD`,
   `APPROVAL_REQUEST_TTL_HOURS`, `ACTION_AUTHORIZATION_TTL_HOURS`.
3. UI: `python -m streamlit run app/streamlit_app.py` → *Approval Center* → sign in.
   CLI: `$env:GROWW_OPERATOR_PASSWORD` for the session, or let the CLI prompt.

For deployment, serve the app over TLS and put it behind SSO/OIDC or an authenticating reverse proxy
(Phase 10). Do not expose the Approval Center publicly with only the built-in credential check.

## 2. Live Groq validation

Required local configuration:

```dotenv
LLM_PROVIDER=groq
LLM_MODEL=openai/gpt-oss-120b      # or another Groq model with JSON-schema output
GROQ_API_KEY=<your own key>        # never copied from another project
RAG_USE_LLM=true
WEEKLY_USE_LLM=true
```

Also required: a built index (`python -m groww_capstone.jobs.index build`).

```powershell
python -m groww_capstone.jobs.live_llm_smoke                 # readiness only; no network
python -m groww_capstone.jobs.live_llm_smoke --confirm-live  # real requests — only when you authorize it
```

The report shows, per synthetic question and for the weekly run: configured model and the model ID
the provider reported, `provider_called`, request count, accepted/rejected structured outputs, safe
error codes, `fallback_used`, stage decisions, reviewer verdicts / weekly validation results, and an
overall `live_model_validated` (false when every result came from a deterministic fallback).

Status history: 2026-12-07 readiness = pending (no key). 2026-12-10: key configured locally by the
operator; live runs recorded in §2a.

Phase 8.1 report additions: `totals`, `operation_summary` (per LLM operation: calls, accepted,
failed calls = deterministic fallback, requests, responses received, provider errors,
provider-side output failures, local validation failures, repair retries, budget exhaustion,
error-code counts, status `live_ok`/`partial`/`failed`), and per client `responses_received`,
`provider_output_failures`, `local_validation_failures`, `error_code_counts`, `operations`.
`live_model_validated` is only an aggregate; judge each operation by `operation_summary`.

## 2a. Phase 8.1 — live Groq diagnostics and fixes (2026-12-10)

All live inputs were SYNTHETIC (smoke questions, smoke reviews, a synthetic evidence line);
in-memory databases; `EXTERNAL_ACTION_MODE` unchanged (`dry_run`); no Docs/Gmail action.

### Original live smoke (operator-run, before the fixes)

Reported by the operator (the raw output was not retained as a file): live model validated
`true`; provider-reported model `openai/gpt-oss-120b`; 16 requests; 5 accepted structured
outputs; 9 provider errors; 4 factual investor drafts; all 8 investor outcomes passed the
independent deterministic review; weekly action proposals live; pulse and canonical explainer
completed; weekly run `awaiting_approval` with 0 blocking validation failures. Failing:
`rag_plan` (provider_error), `reviewer_second_opinion` (provider_error),
`weekly.theme_clustering.v1` (`schema_rejected_by_provider` on attempt and repair → fallback to
`deterministic_lexicon`); `structured_outputs_rejected` stayed 0 despite the rejection events.

### Root causes (verified with targeted live requests, Groq SDK 1.7.0)

| Operation | Live evidence | Root cause |
|---|---|---|
| `rag_plan` | HTTP 400, `invalid_request_error`, `param=response_format`, message refers to `required`/schema | `LlmQueryProposal.candidate_source_ids` has a default → not in `required`. Groq strict mode (`strict: true`, used for gpt-oss) requires **every** property in `required` |
| `reviewer_second_opinion` | identical HTTP 400 | `LlmReviewOpinion.concerns` has a default → same strict-mode violation |
| `weekly.theme_clustering.v1` | schema accepted; 4 calls at the 800-token budget: completion 717/800/800/751 tokens incl. 73/218/185/54 **reasoning** tokens; 2 of 4 `finish_reason=length` | gpt-oss reasoning tokens count toward `max_completion_tokens`; the 12-review clustering output needs ~500–700 content tokens, so 800 is too small. `GroqProvider` raised `LlmOutputError` on truncation, and the client labelled every `LlmOutputError` `schema_rejected_by_provider` — the schema was never rejected |
| telemetry | — | the client's `LlmOutputError` branch neither counted a rejected output nor a repair retry, and re-sent the identical request |

The operations that worked live (`rag_draft`, `weekly.actions.v1`) — and `orchestrator_topic` —
already listed every property as required. `pattern`, `minLength`/`maxLength`, `minItems`/`maxItems`, `enum`
and `$defs`/`$ref` were all accepted by strict mode in these runs (the Groq docs do not list
supported keywords; this is observed behaviour only).

### Fixes

* `llm/schema.py` (central): `provider_schema()` lists every property in `required`, turns an
  originally optional property into `anyOf [<schema>, null]`, sets `additionalProperties: false`
  on every object and drops `default`; `strip_null_optionals()` removes such `null`s before
  **unchanged** local Pydantic, semantic and privacy validation (required fields, enums, length
  limits and extra-key rejection still apply). `strict_schema_issues()` is a pre-flight check:
  `GroqProvider` refuses an incompatible strict schema locally without spending a request.
* `llm/groq_provider.py`: safe classification (`ProviderFailure`): authentication, permission,
  rate_limited, connection_error, timeout, model_not_found, unsupported_parameter,
  invalid_request_schema, invalid_request, server_error, structured_output_generation_failed
  (`json_validate_failed`), output_truncated, empty_output, provider_error. Built from the SDK
  exception class, HTTP status and allowlisted fields only; the provider message is inspected
  locally for fixed keywords and never stored, logged or chained (`from None`).
* `llm/client.py`: per-call `max_output_tokens` (never below `LLM_MAX_OUTPUT_TOKENS`, capped at
  4000); corrected counters (requests attempted, responses received, accepted, provider-side
  output failures, local validation failures, provider errors by kind, repair retries, budget
  exhaustion, per-operation `operations`). Provider-side output failures count as rejected
  outputs and get the same single bounded repair (code-only note). Provider errors (incl. 429)
  are still never retried by the client; SDK transport retries remain `TRANSPORT_MAX_RETRIES=2`.
* `feedback/themes.py`: clustering budget `800 + 60 × reviews` (12 reviews → 1520 tokens).
* `jobs/live_llm_smoke.py`: `totals` and `operation_summary`.
* `logging.py`: `http_status` added to the log allowlist (integer only).

Deterministic rules stay authoritative: the reviewer LLM can only add WARNING findings to a
passing draft and is not asked after a deterministic failure (existing test
`test_llm_second_opinion_never_overrides_deterministic_failures`).

### Targeted live tests (post-fix; real client path; 1 request each)

`rag_plan` accepted (1 query, source IDs within the allowed list); `reviewer_second_opinion`
accepted (`agree`); `weekly.theme_clustering.v1` accepted (`llm_structured`, 4 themes, budget
1520). 0 provider errors, 0 repairs; model `openai/gpt-oss-120b`. (Before the fixes, 2 raw-SDK
schema probes for the planner/reviewer and 4 clustering probes were also sent — evidence above.)

### Full live smoke retest (post-fix, run once)

Saved verbatim in `eval/results/phase8_1_live_llm_smoke_retest_v1.json`.

| | Count |
|---|---|
| Requests attempted / responses received | 17 / 17 |
| Accepted structured outputs | 14 |
| Rejected outputs (all local validation) | 3 (`omitted_condition` ×2, `action_advice_language` ×1) |
| Provider-side output failures / provider errors / budget exhaustion | 0 / 0 / 0 |
| Repair retries | 2 |

| Operation | Calls | Accepted | Requests | Status |
|---|---|---|---|---|
| `rag_plan` | 5 | 5 | 5 | live_ok |
| `rag_draft` | 4 | 3 | 5 | partial — 1 draft rejected twice by the deterministic grounding validator (`omitted_condition`); the deterministic draft was used |
| `reviewer_second_opinion` | 4 | 4 | 4 | live_ok (4 × `agree`) |
| `weekly.theme_clustering.v1` | 1 | 1 | 1 | live_ok (`llm_structured`) |
| `weekly.actions.v1` | 1 | 1 | 2 | live_ok after 1 repair (`action_advice_language` rejected locally) |
| `orchestrator_topic` | 0 | — | 0 | not called in this run (the orchestrator did not need a topic hint) |

Investor outcomes: 4 factual, 2 insufficient_evidence, 1 refusal, 1 clarification; every final
review `pass` (one draft passed on its second review round). Weekly: `awaiting_approval`, theme
discovery and actions `llm_structured`, no fallback, pulse and explainer completed, 0 blocking
validation failures. Provider-reported model: `openai/gpt-oss-120b`.

Post-run correction: `operation_summary.*.error_code_counts` in that run counted distinct codes
per client (bug in the new aggregation; rag_draft showed 1 instead of 2). Fixed and regression-
tested after the run; the corrected counts are stored beside the raw output in the same file.

### Remaining limitations

* The clustering budget is capped at 4000 tokens: weeks with more than ~50 eligible reviews may
  still be truncated and fall back to the deterministic lexicon (reported as such).
* `rag_draft` outputs are sometimes rejected by the deterministic grounding rules (by design).
* Strict-mode keyword support is observed, not documented by Groq; the pre-flight check covers
  only the documented requirements (all properties required, `additionalProperties: false`).
* SDK transport retries (≤ 2 for connection/408/409/429/5xx) happen inside one counted request.
* One live retest only; behaviour is non-deterministic run to run.

## 3. Live MCP (Google Docs append, Gmail draft)

Prerequisites on the **MCP server** (owned and configured by you; the reference repository is not
modified by this project): Google Cloud project with Gmail API + Google Docs API; OAuth client and
tokens (`npm run auth` locally, or `GOOGLE_TOKENS_JSON` on the host); `MCP_TRANSPORT=streamable-http`;
`MCP_AUTH_TOKEN_SHA256=<hash>` generated with `npm run auth:token`; `ENABLED_TOOLS` left at the
default (`gmail_create_draft,google_docs_append_content` — do not enable `gmail_send_email`); HTTPS.

Local configuration of this application:

```dotenv
EXTERNAL_ACTION_MODE=dry_run              # first; switch to live only for the authorized test
MCP_ENDPOINT=https://<your-mcp-host>/      # the server ROOT URL (not /mcp)
MCP_BEARER_TOKEN=<plaintext token printed by npm run auth:token>
GOOGLE_DOCS_DOCUMENT_ID=<ID of a test document the Google account can edit>
GMAIL_DRAFT_RECIPIENTS=<your own address>  # drafts only; nothing is sent
```

Suggested sequence (each live step only after you explicitly authorize it):

1. `python -m groww_capstone.jobs.approvals mcp-smoke` — offline, MOCKED contract smoke.
2. `python -m groww_capstone.jobs.approvals mcp-smoke --check-endpoint --confirm-network` —
   handshake + `tools/list` against your endpoint; **no tool call, nothing written**.
3. Approve a pulse (Approval Center or `approve`), then `docs-preview` / `gmail-preview`, check the
   exact text and masked destination, then `authorize --action docs --payload-sha256 <hash>`.
4. `execute --mode dry_run` (no I/O). Then set `EXTERNAL_ACTION_MODE=live` and run
   `execute --mode live --confirm-live` for **one** authorization; verify the Google Doc.
5. Separately authorize and execute the Gmail draft; verify it appears in Drafts and was not sent.
6. If a result is `outcome_unknown`, check the destination and `reconcile`; never re-run blindly.

Record live results in a new file (e.g. `eval/results/phase7_live_mcp_v1.json`) labelled as genuine
external operations, separate from the offline demonstration.

## 3a. Local live-testing checklist (verified against the CLI definitions, Phase 8)

Arguments checked in `jobs/approvals.py` and `jobs/live_llm_smoke.py` on 2026-12-08. The two
offline forms were run (readiness `pending`, not executed; MCP smoke labelled MOCKED); the
endpoint form refused without `--confirm-network`. No live command was run.

| # | Step | Command / setting | Network? |
|---|---|---|---|
| 1 | Operator hash (prompts twice, ≥ 12 chars, prints only the hash) | `python -m groww_capstone.jobs.approvals hash-password` | No |
| 2 | Operator account | `OPERATOR_ACCOUNTS=<id>:<hash>` in an uncommitted `.env` or the shell | No |
| 3 | Groq readiness | `GROQ_API_KEY`, `LLM_MODEL`, `RAG_USE_LLM=true`, `WEEKLY_USE_LLM=true`; then `python -m groww_capstone.jobs.live_llm_smoke` (prints `live_validation`) | No |
| 4 | Live Groq smoke — **only with your authorization** | `python -m groww_capstone.jobs.live_llm_smoke --confirm-live` | Yes (Groq) |
| 5 | MCP settings | `MCP_ENDPOINT` (HTTPS root URL), `MCP_BEARER_TOKEN`, `GOOGLE_DOCS_DOCUMENT_ID`, `GMAIL_DRAFT_RECIPIENTS`, `EXTERNAL_ACTION_MODE=dry_run` | No |
| 6 | Offline contract smoke | `python -m groww_capstone.jobs.approvals mcp-smoke` | No (mocked) |
| 7 | Endpoint handshake + `tools/list` — **only with your authorization** | `python -m groww_capstone.jobs.approvals mcp-smoke --check-endpoint --confirm-network` | Yes (no tool call) |
| 8 | UI check | Settings page: Groq shows *Configured · not verified*; MCP shows *Configured · not verified* until the ledger holds a succeeded live execution for **both** tools (then *Live verified*, see §3b); destinations *configured* | No |
| 9 | Dry-run delivery | Approval Center → approve pulse → authorize Docs → Execute (dry_run); same for Gmail separately | No |
| 10 | Live write — **separate explicit authorization per action** | `EXTERNAL_ACTION_MODE=live`; Approval Center *Execute LIVE* checkbox, or `approvals execute --mode live --confirm-live` | Yes |

Groq: the application persists no live-verification record, so the dashboard never shows Groq as
*Live verified*. MCP: since the Phase 8.1 closure the dashboard derives the MCP state from the
persisted execution ledger (`ui.readmodels.live_mcp_evidence`): *Live verified* only when
`external_executions` holds a `mode='live'`, `status='succeeded'` row for **both** Docs append and
Gmail draft and the integration is still configured. Dry-run, failed and in-flight rows never
count. Record any authorized live result in a new, clearly labelled results file.

## 3b. Phase 8.1 closure — genuine live MCP execution (2026-12-10)

Genuine external operations, executed by the operator from their own shell
(`$env:EXTERNAL_ACTION_MODE='live'` for that shell only; `.env` stayed `dry_run`) with
`approvals execute --mode live --confirm-live`, once per authorization. Target: weekly pulse
`wrun_utoubrwmtdvkotymthocwctowfr` revision 1 (content SHA-256 `ab56a4e8…1e724`). Evidence is the
runtime execution ledger (read read-only); full record in `eval/results/phase8_1_live_mcp_v1.json`.

| Attempt | Action | Mode | Status | Time (UTC) | Detail |
|---|---|---|---|---|---|
| Docs 1 | Docs append | dry_run | `dry_run_completed` | 07:19:24 | `not_sent_dry_run` |
| Gmail 1 | Gmail draft | dry_run | `dry_run_completed` | 07:22:42 | `not_sent_dry_run` |
| Docs 1 | Docs append | live | `failed` | 07:29:22 | `GOOGLE_TOKEN_REFRESH_FAILED` (server failed before the Docs API call; nothing written) |
| Docs 2 | Docs append | live | `failed` | 07:35:15 | `GOOGLE_TOKEN_REFRESH_FAILED` |
| Docs 3 | Docs append | live | `failed` | 07:35:45 | `GOOGLE_TOKEN_REFRESH_FAILED` |
| — | OAuth re-auth on the MCP host; live handshake + `tools/list` 08:10 (healthy; only `gmail_create_draft`, `google_docs_append_content`) | | | | |
| Docs 4 | Docs append | live | **`succeeded`** | 08:15:29 | `appended`, 1621 characters |
| Gmail 1 | Gmail draft | live | **`succeeded`** | 08:16:05 | `draft_created` (draft only; the server exposes no send tool) |

Both action authorizations are now `consumed`; no `reserved`, `executing` or `outcome_unknown` row
exists. The failed attempts did not consume the Docs authorization (by design) and remain in the
append-only ledger. The ledger stores hashes of the external references, never document IDs,
draft IDs or recipients. The success statuses are the MCP server's validated responses as
recorded by the gateway; a visual check of the Google Doc and the Gmail Drafts folder is not
recorded by this application and was not part of this verification.

Remaining security actions: rotate the Google OAuth client secret and refresh token, and the MCP
bearer token, because they were exposed in local files and terminal sessions during recovery; the
temporary local token store and `.env` backup created during recovery were deleted on 2026-12-10.

## 4. Pricing source decision (pending)

`https://groww.in/pricing` remains a **candidate** source; `groww.in` is not an approved host, so it
is not registered and the trading-charge / withdrawal explainers stay blocked until you confirm the
permitted Groww URLs.
