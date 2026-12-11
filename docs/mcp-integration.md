# MCP Integration — Google Docs append and Gmail draft (Phase 7)

Status: **implemented, verified offline against a fake MCP transport, and live-verified once per
tool** (Phase 8.1 closure, 2026-12-10): one real Google Docs append (`appended`, 1621 characters)
and one real Gmail draft (`draft_created`) succeeded against the operator's deployed `mcp-server-4`,
after three `GOOGLE_TOKEN_REFRESH_FAILED` Docs attempts that were fixed by Google OAuth
re-authentication on the server. Evidence: the execution ledger and
`eval/results/phase8_1_live_mcp_v1.json`; walkthrough in `docs/live-integration-setup.md` §3b.
Live execution stays off by default (`disabled`; the local configuration is `dry_run`).

## 1. Reference server contract (inspected, `../mcp-server-4`, read-only)

Sources inspected: `src/mcp/server.ts`, `src/mcp/tools/registry.ts`, `src/mcp/tools/handlerUtils.ts`,
`src/validation/schemas.ts`, `src/http/auth.ts`, `src/http/routes.ts`, `src/errors/*.ts`,
`src/config/tools.ts`, `src/services/googleDocsService.ts`, `src/integrations/googleDocs/docsClient.ts`,
`docs/authentication.md`, `docs/deployment-plan.md`, `README.md`; and the read-only
`../groww-review-agent/src/groww_pulse/delivery/{mcp_client,contract,ledger}.py`.

| Item | Observed |
|---|---|
| Transport | MCP **streamable HTTP** (`@modelcontextprotocol/server` 2.0.0 `createMcpHandler`; serves the 2026-07-28 revision and, by default, 2025-era clients **statelessly**). Also stdio for local use. |
| Endpoint | **Root path `/`** (`POST`). `GET /` (service info) and `GET /health` (`{"status":"ok"}`) are plain HTTP routes, not health signals. OAuth routes `/oauth/start`, `/oauth/callback` are off by default (404). |
| Tool discovery | JSON-RPC `initialize` → `notifications/initialized` → `tools/list`. |
| Tools | `gmail_create_draft`, `google_docs_append_content` (default `ENABLED_TOOLS`); `gmail_send_email` exists but is opt-in. |
| `google_docs_append_content` input (zod `.strict()`) | `documentId` (string, required), `content` (string, required), `tabId` (string, optional), `ensureLeadingNewline` (boolean, default false). Success: `{ok:true, action, status:"appended", documentId, charactersAppended, revisionId}`. |
| `gmail_create_draft` input (`.strict()`) | `to` (email[] ≥ 1), `cc`, `bcc` (email[], default []), `subject`, `body` (non-empty), `bodyType` (`text`/`html`, default text). Success: `{ok:true, action, status:"draft_created", draftId, threadId}`. |
| Result envelope | `structuredContent` and JSON text content; failure `{ok:false, action, error:{code, message, retryable}}` with `isError: true`. Codes: `INVALID_INPUT`, `AUTH_NOT_CONFIGURED`, `GOOGLE_AUTH_REQUIRED`, `GOOGLE_TOKEN_REFRESH_FAILED`, `INSUFFICIENT_SCOPE`, `GMAIL_DRAFT_CREATE_FAILED`, `GMAIL_SEND_FAILED`, `DOC_NOT_FOUND`, `DOC_PERMISSION_DENIED`, `DOC_APPEND_FAILED`, `GOOGLE_RATE_LIMITED` (retryable), `GOOGLE_API_UNAVAILABLE` (retryable), `PAYLOAD_TOO_LARGE`, `INTERNAL_ERROR`. |
| Bearer auth | Every MCP request needs `Authorization: Bearer <token>`; the server stores only SHA-256 hashes (`MCP_AUTH_TOKEN_SHA256`) and refuses to start streamable-http without them. Missing/invalid → HTTP 401 `{"error":"unauthorized"}`. |
| Google OAuth | Server-side only: scopes `gmail.compose` and `documents`; tokens via `GOOGLE_TOKENS_JSON` or a token file. The client never sees Google credentials. |
| Retry behaviour | Server-side: none for tool calls; Google errors mapped with a `retryable` flag. |
| Idempotency | **None**: strict schemas reject unknown fields (no idempotency key), both write tools declare `idempotentHint: false`. |
| Limits | `MAX_EMAIL_BODY_BYTES`, `MAX_DOC_APPEND_BYTES` (default 1 MiB). |
| Deployment | Node ≥ 20, Dockerfile, Railway (`MCP_TRANSPORT=streamable-http`, `MCP_HOST=0.0.0.0`, `PORT`); OAuth client and token store must be configured by the server owner. |

The groww-review-agent reference used the official `mcp` Python SDK against the same root endpoint
and recorded a prior Railway deployment in its own docs. This project does **not** assume any
endpoint: `MCP_ENDPOINT` must be configured explicitly.

### Server-side changes that would help (documented only; reference repo not modified)

1. An optional idempotency key (e.g. `clientRequestId`) stored server-side for a bounded window, so
   a retried append/draft could be de-duplicated — today exactly-once delivery is impossible.
2. A read-only lookup (draft by ID / document revision) to support automated reconciliation of
   unknown outcomes.

## 2. Client (`groww_capstone.delivery.mcp_client.McpClient`)

* httpx-based JSON-RPC over streamable HTTP (JSON or SSE responses; `Mcp-Session-Id` echoed); no new
  dependency. Protocol version sent: `2025-06-18` (served by the reference server's stateless
  2025-era fallback). Verified against the live deployment on 2026-12-10 (handshake,
  `tools/list`, one `google_docs_append_content` and one `gmail_create_draft` call).
* `SecretStr` bearer token; connect timeout (`MCP_CONNECT_TIMEOUT_SECONDS`, 5 s) and request timeout
  (`MCP_TIMEOUT_SECONDS`, 30 s); no redirects; live mode requires `https` (config validation).
* Explicit allowlist (`contract.ALLOWED_TOOLS`) and our own strict argument schema checked **before
  any I/O**; `gmail_send_email` can never be called. `tools/list` contract re-checked every call.
* Bounded retries (`MCP_HANDSHAKE_RETRIES`, default 2) only for the handshake (connect errors, 429,
  5xx). **`tools/call` is never retried.**
* Outcome classification: handshake failure / connection never opened / HTTP 401-403 / JSON-RPC
  invalid params / `isError` envelope → `failed`; read timeout or broken connection after sending,
  HTTP 5xx, malformed or unexpected result, document mismatch → `outcome_unknown`.
* Results carry codes, status, `charactersAppended` and a SHA-256 of the external reference only.
  Raw responses, tokens, document IDs and recipients are never logged or returned.

## 3. Execution gateway and ledger (`delivery/gateway.py`, table `external_executions`)

Order before dispatch: operator session → external-action mode → authorization approved, unexpired,
written by the service → content approval still approved → current pulse revision/hash equal the
authorization → destination fingerprint equal (else invalidate `destination_changed`) → package
manifest equal (else `package_changed`) → payload hash equal (else `payload_changed`) → privacy scan
of payload content → transactional reservation (trigger re-checks the binding; partial unique index
allows one live execution per authorization in `reserved/executing/succeeded/outcome_unknown`) →
`executing` immediately before `tools/call` → persist result; success consumes the authorization.

States: `reserved → executing → succeeded | failed | outcome_unknown`; `reserved → failed |
cancelled`; dry runs `reserved → dry_run_completed`; `outcome_unknown → succeeded | failed` only by
operator reconciliation. Terminal rows and binding columns are immutable; rows cannot be deleted.

### Unknown outcomes and recovery

1. The execution is `outcome_unknown`; replay is refused (`duplicate_execution_refused`).
2. The operator checks the Google Doc (last appended section, hash line at its end) or the Gmail
   Drafts folder (subject `[Draft] Groww weekly review pulse <week>`).
3. `reconcile --outcome confirmed_written` (consumes the authorization) or `confirmed_not_written`
   (frees the slot for an explicit new attempt).
4. `recover-stale` converts rows left by a crashed process: `reserved` → `failed`
   (`abandoned_before_dispatch`), `executing` → `outcome_unknown`.

The local ledger prevents duplicate dispatch from this application. It cannot guarantee
exactly-once delivery because the server has no idempotency support.

## 4. Modes

| `EXTERNAL_ACTION_MODE` | Behaviour |
|---|---|
| `disabled` (default) | Previews and authorizations allowed; execution refused. |
| `dry_run` | Execution records `dry_run_completed`; no network I/O; never shown as delivered. |
| `live` | Requires `https` `MCP_ENDPOINT` + `MCP_BEARER_TOKEN`; dry runs still allowed; live execution additionally needs `--confirm-live` (CLI) or the live checkbox (UI). |

## 5. Tests (offline, mocked)

`tests/unit/test_phase7_auth_mcp_client.py` (fake server: success Docs/Gmail, SSE, auth failure,
missing credentials, contract mismatch, unapproved tool, bounded handshake retries, network failure,
timeout after dispatch, 5xx, invalid response, invalid params, Google auth error, document mismatch)
and `tests/integration/test_phase7_delivery.py` (authorization separation, exact preview = payload,
content/authorization missing, destination/package/payload change, invalidated, expired, tampered,
DB-level binding refusal, dry-run, disabled, duplicate, concurrent threads, reconciliation, stale
recovery, ledger immutability, PII before dispatch, no send capability). Every result labelled
"succeeded" in these tests is **mocked delivery**.

Phase 8.1 additions: `tests/integration/test_phase8_1_execution_ux.py` (in-flight guard, execution
nonce, token-refresh guidance, no automatic retry) and
`tests/integration/test_phase8_1_health_evidence.py` (dashboard MCP health comes only from succeeded
live ledger rows for both tools; dry-run/failed rows and configuration alone never count).

## 6. Live verification (Phase 8.1 closure)

| Check | Result |
|---|---|
| Live handshake + `tools/list` (2026-12-10 08:10 UTC) | healthy; tools exactly `gmail_create_draft`, `google_docs_append_content`; no forbidden tool |
| Docs append, live attempts 1–3 | `failed` `GOOGLE_TOKEN_REFRESH_FAILED` (no write; authorization kept) |
| Docs append, live attempt 4 | `succeeded`, `appended`, 1621 characters |
| Gmail draft, live attempt 1 | `succeeded`, `draft_created`; never sent |
| Duplicate protection | one succeeded live row per authorization; both authorizations `consumed` |

The dashboard's *Integration health* shows MCP as *Live verified* from these ledger rows (point-in-time
evidence: OAuth tokens can later expire or be revoked, which would surface as
`GOOGLE_TOKEN_REFRESH_FAILED` on the next attempt).
