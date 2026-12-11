# Security and Privacy — Groww Agentic Capstone

| Field | Value |
|---|---|
| Status | v1 (Phase 2), extended through Phase 6 |
| Last updated | 2026-12-07 |

## 1. PII threat model

| Asset | Where it could enter | Where it could leak | Control |
|---|---|---|---|
| PAN, Aadhaar, bank account, card, OTP/PIN/CVV, phone, email, UPI ID, demat/client IDs, cued names | Review CSV text, investor questions, human edits, LLM output | DB rows, logs, exception messages, tracebacks, agent state, checkpoints, LLM prompts, MCP payloads, Streamlit UI, temp files | Central privacy service + guards at every boundary (§4); `SafeText` model fields; no raw stores |
| Secrets (Groq key, MCP bearer token) | Environment / `.env` | Logs, UI, repr, exceptions, git | `SecretStr`; `safe_summary()` exposes presence only; log scanner masks token shapes and registered literals; `.gitignore` |
| Destinations (Doc ID, recipient emails) | Environment | Logs, DB | `SecretStr`; DB stores only a SHA-256 fingerprint + non-sensitive label |

Attackers considered: an investor pasting identifiers; a reviewer whose review contains identifiers; a
prompt-injection in review text trying to make an agent emit or exfiltrate data; an operator mistake
(approving one action and having another executed); a replayed execution.

## 2. Secret management

- Secrets only from environment or a local `.env` (gitignored). `.env.example` has placeholders only.
- Config fields `GROQ_API_KEY`, `MCP_BEARER_TOKEN`, `GOOGLE_DOCS_DOCUMENT_ID`, `GMAIL_DRAFT_RECIPIENTS`
  are `SecretStr`. `Settings.safe_summary()` reports only whether they are set.
- At startup, configured secret values are registered with the log masker as literals.
- Offline mode (tests, dev) needs no secrets. `EXTERNAL_ACTION_MODE=live` refuses to start without
  an HTTPS MCP endpoint and bearer token.
- Production secrets live in the deployment platform's secret store (Phase 10).

## 3. Logging restrictions

- All application logging goes through `log_event(logger, event, **fields)`.
- Event names must match `^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$`.
- Only allowlisted field names are emitted (`ALLOWED_LOG_FIELDS`); others are dropped and counted.
- Field values must be bool/int/float/None or short identifier-like strings; every string value is
  PII-scanned and secret-scanned. Failing values are replaced with `[withheld]`.
- Exceptions are logged as `error_type` + `error_code` only, never `str(exc)` or tracebacks of
  third-party exceptions.
- The JSON formatter scans the final line for PII and secret shapes as **defense in depth**. Log
  redaction is not the primary control; not writing content in the first place is.
- Third-party loggers (`httpx`, `httpcore`, `urllib3`, `groq`, `openai`, `langchain`, `langgraph`,
  `fastembed`, `mcp`) are set to WARNING, and LangChain/LangSmith tracing env vars are forced off by
  `logging.configure_logging()`.

## 4. Boundaries

| # | Boundary | Guard | Policy |
|---|---|---|---|
| 1 | Investor question persistence | `guard_investor_question` | Redact; reject if ambiguous or not safely sanitizable |
| 2 | Review persistence | `guard_review_text` (+ repository re-check) | Redact; reject if ambiguous |
| 3 | Structured agent state creation | `guard_agent_state` | Reject any finding (state must be built from sanitized data) |
| 4 | External LLM requests | `guard_llm_request` | Reject any finding |
| 5 | Logging | `guard_log_fields` | Withhold field |
| 6 | MCP payload execution | `guard_mcp_payload` | Reject any finding (keys and values, nested) |
| 7 | Human edits | `guard_human_edit` | Reject any finding (the human must remove it) |

Repositories re-scan every free-text value at write time and refuse anything with a detectable finding
(stored text must already be sanitized; placeholders such as `[PAN]` never match).

## 5. Prompt privacy boundary

Prompts are built only from sanitized DB text and validated state. `guard_llm_request` scans every
message (nested) immediately before the provider call. LLM output is untrusted: it is parsed into
`SafeText` models, so an output containing an identifier is rejected rather than stored.

## 6. Database privacy boundary

No raw review store, raw question store, unredacted quarantine, or raw-input cache exists. Rejected
rows are counted by reason code only; their content is discarded. Review IDs are derived from the
source's external review ID (validated as a safe identifier), never from hashed raw content. The
dedupe hash is computed over **sanitized** text.

## 7. Agent state privacy boundary

Agent state (Phase 4) is created only through `guard_agent_state`. Checkpoints (SqliteSaver) therefore
contain only sanitized data. State holds chunk IDs and scores rather than full documents.

## 8. MCP authorization boundary

The MCP server (`mcp-server-4`) enforces bearer auth and a tool allowlist but has **no** notion of our
approvals. Our executor (Phase 7) is the enforcement point: valid authorization record → hash and
destination fingerprint recomputed and matched → `guard_mcp_payload` → ledger reservation → call.
Anyone holding the MCP bearer token can bypass our approvals by calling the server directly, so the
token must be held only by the executor's runtime.

## 9. Approval bypass prevention

- Authorization rows bind action type, target, revision, content SHA-256, destination fingerprint,
  approver, timestamp. Binding columns are immutable (DB trigger).
- A new content revision invalidates earlier approvals (DB triggers on revision tables).
- An action authorization must reference a content approval for the same target/revision/hash.
- No CLI `--force`; `unknown` outcomes require manual reconciliation.

## 10. Replay and duplicate execution prevention

`execution_id = sha256(action_type | target_type | target_id | revision | content_sha256 |
destination_fingerprint)`. The ledger's primary key and the unique `approval_id` column make a second
reservation fail at the database level, regardless of process restarts.

## 11. Known limitations of free-text PII detection

- Rule-based detection cannot find every identifier: spelled-out numbers outside the patterns below,
  digits written with letters (`O` for `0`), identifiers split across many words, images, and
  non-Latin scripts are not reliably detected.
- Personal names are detected only after explicit cues ("my name is …"). Uncued names are not detected.
- Short codes are treated as OTPs near an OTP/PIN/CVV cue (before or after it, repeated values
  included). Since Phase 3, an unlabelled 4–8 digit message on its own, or a 6-digit number in a short
  message (≤ 6 words) without a currency/unit or a benign label (order, ticket, reference…), fails
  closed as `AMBIGUOUS_NUMBER`. Longer texts with unlabelled 6-digit numbers are still not flagged.
- Spelled-out digits are detected when ≥ 4 digit words follow a sensitive cue (OTP, Aadhaar, PAN,
  card, account, phone, folio…) or when ≥ 6 digit words appear anywhere; other spellings ("double
  nine", mixed words and digits) are not.
- Conservative choices cause false positives: long digit runs (e.g. unformatted large amounts) are
  redacted or rejected, and a 4–8 digit number near "OTP" (including a year) is redacted.
- The system never claims universal or mathematically proven PII detection. When content cannot be
  classified safely, it is rejected.

## 12. Official-source fetching (Phase 3)

- **Allowlist**: only exact registry URLs (host + path + query) are fetched; links inside fetched
  content are never followed. Redirects are validated hop-by-hop and must resolve to the same source.
- **SSRF**: every resolved address must be public (private, loopback, link-local, multicast, reserved,
  unspecified, and non-global addresses are refused). Residual risk: httpx resolves the name again
  when connecting (DNS-rebinding window); acceptable for three fixed public hosts, documented here.
- **Limits**: connect/read timeouts, streamed 3 MB cap, HTML content types only, ≤ 2 attempts for
  transient errors only, 2 s minimum interval per host; `trust_env=False` (no proxy/netrc).
- **Access restrictions**: `robots.txt` is honoured; 401/403 are final. No user-agent spoofing,
  CAPTCHA solving, cookie replay, or other anti-bot bypass.
- **Untrusted content**: HTML is parsed as data; scripts/forms/navigation removed; JSON-LD read only
  for known string fields; blocks that address an AI ("ignore previous instructions…") are excluded
  and flagged; placeholders and error/challenge pages are never verified; contact identifiers are
  redacted by the central detector before anything is stored. Raw HTML is never stored.
- **Snapshots** (runtime dir, not committed) hold sanitized blocks only and are SHA-256 verified on
  load; the index re-verifies snapshot hashes and chunk offsets.

## 13. Phase 3 privacy integration and hardening

- Guards wired into new consumers: extraction (redaction), snapshot writes (rescan), graph state
  (every node update), LLM requests and outputs, CLI diagnostics (query guarded before any work).
- Numeric leaves of guarded structures (offsets, counts) skip short-message heuristics; dates are
  masked before standalone-code checks.
- External review IDs: UUID formatting no longer exempts an ID. UUID-shaped IDs are rejected when any
  hyphen-delimited group contains ≥ 9 consecutive digits (identifier-length); other IDs get the full
  detector. Measured cost: 1 of the 73 historical IDs would be rejected on re-import (fail closed).
  The external ID is still stored for deduplication (opaque internal `review_id`s are used everywhere
  else); replacing it with a keyed hash is a candidate follow-up.
- Separated PAN/Aadhaar (`ABCDE.1234.F`, `A B C D E 1 2 3 4 F`, `1234_5678_9012`) are detected; PAN
  without a cue requires upper case to avoid prose false positives.
- Prompt-injection text in user questions is refused by the scope router; in retrieved content it is
  excluded at extraction, and the default drafter is extractive (no model to steer).

## 13a. Phase 4 privacy boundaries (investor loop)

| Boundary | Control | Test |
|---|---|---|
| Queue submission | `guard_investor_question` before any write; identifier-only/ambiguous input rejected and never stored; result carries category counts only; repository re-scans on write | `test_phase4_queue.py`, `test_phase4_privacy_canary.py` |
| Graph state | every node update passes `guard_agent_state`; sanitized text re-validated inside nodes; state holds codes/IDs/scores and evidence-verbatim or code-owned text only | `test_phase4_investor_graph.py`, canary |
| Checkpoints | **none** — no checkpointer is used; crash recovery is by queue lease | n/a |
| Draft persistence | `_ensure_sanitized` on body, routing note, documents, options; claim evidence stores IDs/offsets only | canary (DB file scan) |
| Provider requests/responses | `guard_llm_request` before every call; outputs privacy-scanned; questions carrying a redacted identifier are refused (account-specific) **before** any agent calls a model | canary (captured payloads contain no canary and no placeholder) |
| Reviewer output | finding codes and statuses only | `test_privacy_sensitive_output_is_rejected` |
| Exceptions / errors | processing errors stored as `error_<type>` codes; no messages | `test_failure_is_retried…` |
| CLI output | IDs, statuses, codes, drafted text; the submitted question is never echoed; rejected input returns exit code 3 | `test_phase4_cli_app.py`, canary |
| Streamlit | form `clear_on_submit=True`; submitted text never rendered back (only the stored *sanitized* text, labelled); nothing in query parameters; per-session token is random, not user-derived | `test_phase4_cli_app.py` (AppTest) |

**Transient handling vs persistence.** Raw text necessarily exists in memory while it is typed into
the Streamlit widget (Streamlit keeps widget values in per-session memory while the form is open) and
while the CLI argument or HTTP request is being processed. The application never writes raw text to
the database, logs, files, query parameters, or provider requests: the first thing done with it is the
sanitizing guard, and only the guard's output is persisted.

**Legacy review identifiers (audit 2026-12-07).** The `reviews` table stores the source's raw external
review ID (for deduplication) next to an opaque generated `review_id`. Audit of the 73 historical rows
against the current intake rules: 1 external ID failed (a UUID-shaped ID with an identifier-length
digit group), 0 review texts had detector findings, 73/73 internal IDs are opaque. Remediation
(`jobs.remediate_review_ids --apply`, rehearsed on a copy first): the failing external ID was replaced
in one transaction by a letters-only digest (`xid_…`); the opaque `review_id`, text, rating, dates, and
all references are unchanged; nothing was deleted; the change is recorded in `data_remediations`
(opaque ID + reason only). Re-importing the original ID cannot duplicate the row (the intake check
rejects that ID, and the text hash is unique). The identifier is not reproduced anywhere.

## 13b. Phase 5 privacy boundaries (weekly loop)

| Boundary | Control | Evidence |
|---|---|---|
| CSV intake | `guard_review_text` redacts; redacted reviews are never quote-eligible; only allowlisted columns read; no raw store | `test_ingestion.py`, `test_phase5_privacy_canary.py` |
| Agent state | `guard_agent_state` on every weekly node update; state holds IDs/codes/counts and sanitized artefact text; review texts stay in the run workspace | canary records every guarded state |
| Model requests/outputs | Shared budgeted `StructuredLlmClient`: `guard_llm_request` before the provider, privacy scan of parsed output; review text sent as untrusted data with opaque internal IDs only | canary scans captured fake-provider requests and responses |
| Model-generated IDs, keys, URLs | Unknown/duplicate review IDs and theme keys rejected; explainer URLs must equal registry URLs of verified sources | `test_phase5_selection_themes.py`, `test_phase5_explainer.py` |
| Prompt injection in reviews | Treated as data; flagged in the trace; never quoted (`INJECTION` pattern) | `test_phase5_quotes_actions_pulse.py`, synthetic smoke |
| Persistence | Every weekly free-text value re-scanned before write; opaque `rev_…` IDs only — external review IDs never read by the weekly loop or shown in CLI/UI | `test_phase5_cli_app.py` (no external IDs in traceability output) |
| Errors | Weekly failures stored as fixed safe codes; exception text never stored or logged | `test_phase5_weekly_graph.py::test_safe_terminal_failure`, canary failure test |
| External actions | None: the graph ends at the approval gate; `weekly_runs.external_actions` is constrained to 0; previews do not create approvals | `test_phase5_weekly_graph.py`, `test_phase5_persistence.py` |

Canary result (2026-12-07): 6 synthetic rows (PAN ×2 incl. lower-case, spaced Aadhaar, account,
OTP, phone ×2 incl. `+91` split) were all redacted at ingestion (0 quote-eligible); 0 canary hits in
the database dump, logs, runtime files, agent states, captured model requests and outputs, views,
and failure output.

## 13c. Phase 6 privacy and integrity boundaries (connected loops)

| Boundary | Control | Test |
|---|---|---|
| Question normalisation and embeddings | Only intake-sanitized `text_sanitized` is normalised and embedded; embeddings live in memory for one analysis and are **never persisted** | `test_phase6_privacy_canary.py` (DB and runtime-file scan) |
| Counting | Identifier-only input is rejected before storage; questions that carried identifiers are stored redacted and routed account-specific, so they are **never counted**; opaque `occ_` IDs establish uniqueness, never personal identifiers | `test_phase6_privacy_canary.py`, `test_phase6_bidirectional.py` |
| Group IDs, fingerprints | `stable_id` over week, partition and the earliest opaque occurrence ID; fingerprints hash opaque IDs and text hashes. The 64-hex fingerprint is kept only in its hash column, because free-text JSON is privacy-scanned and long digit runs fail closed (found during Phase 6) | `test_phase6_question_frequency.py` |
| Representative question | Medoid text only if never redacted, no injection phrase, and a fresh identifier scan passes; otherwise the code-owned label. The pulse always renders code-owned labels | `test_representative_skips_redacted_text_and_falls_back_to_label` |
| Persistence | Every group label and representative is re-scanned (`_ensure_sanitized`); the analysis, groups and reuse log are append-only (triggers); the weekly-run question identity is immutable | `test_phase6_migration.py` |
| Weekly graph and traces | The `analyse_questions` update passes `guard_agent_state`; the trace holds IDs, counts and codes only | `test_phase6_bidirectional.py` |
| Canonical lookup and reuse | Read-only. Approval is proven by a content approval bound to the exact revision and SHA-256 (not a status string); the content is re-hashed; sources must be registered with the same URL, verified, current and fresh; claim spans are re-verified; `isolated-fixture:` approvers are refused in production; the reused text is verbatim official text and is re-validated by the compliance reviewer (privacy check included) | `test_phase6_canonical_reuse.py` (20) |
| Provider requests | Unchanged guarded client (`guard_llm_request` before every call); Phase 6 adds no new LLM call. The live smoke test remains opt-in | `test_phase6_cli_app.py` |
| CLI and Streamlit | Show opaque IDs, codes, counts, code-owned labels, sanitized representatives and official text only; no approve/publish controls | `test_phase6_cli_app.py` |

Tampering resistance: an attacker who edits explainer bullets, titles or source rows directly in
the DB (even after dropping the content trigger) breaks the approved hash (`content_hash_mismatch`),
and the lookup falls back to fresh retrieval. An approval bound to another hash is refused
(`approval_hash_mismatch`).

## 13d. Phase 7 approval, authentication and delivery boundaries

| Boundary | Control |
|---|---|
| Operator identity | `OPERATOR_ACCOUNTS` holds PBKDF2-SHA256 hashes only (`SecretStr`, registered as secrets for log redaction); sessions are server-side rows storing the SHA-256 of an opaque token; expiry, revocation and lockout (5 failures / 15 min); `AuthenticatedOperator` cannot be constructed by callers; test operators refused in production paths. |
| Approval requests / decisions | Bound to target, revision and SHA-256; decision columns written once (trigger); `decided_via = approval_service:v1`; reasons are code-owned (no free text). |
| Human edits | `guard_human_edit` rejects any detectable identifier before validation or persistence; rejected edits persist nothing and their errors carry codes only. |
| Previews (UI/CLI) | Show exact content and **masked** destinations (`t***@g***.com`, `…last4` document ID) plus fingerprints; raw destinations are never rendered or persisted. |
| MCP payload | `guard_mcp_payload` scans document text, subject and body. Destinations are the operator's trusted configuration, validated by exact match and format — a narrowly scoped rule, not a detector exception; untrusted investor/review content can never become a destination. |
| MCP transport | Bearer token as `SecretStr`, https required in live mode, no redirects, timeouts, allowlisted tools only, strict argument schema before I/O; raw responses are never logged or stored. |
| Execution ledger / audit | Payload and destination hashes, opaque IDs, codes, SHA-256 of external references; no payload text, recipients or document IDs. |
| Errors | `AppError` public messages and reason codes only; third-party exception text is never echoed. |

Verified by `test_phase7_migration_privacy.py` (canaries through edits, previews, approvals,
payloads, captured transport, ledger, logs, runtime files) and demo step 17 (0 leaks).

## 13e. Phase 8 interface privacy audit

| Surface | Behaviour | Evidence |
|---|---|---|
| Question input | Form clears on submit; text is never echoed; only the guarded, sanitized stored text is shown, as plain text. Streamlit holds the typed value in transient widget memory while the form is open (not persisted by the application). | `test_queue_submission_never_echoes_identifiers` (PAN-shaped canary absent from rendered output and DB) |
| CSV upload | Bytes stay in memory, are written to a `TemporaryDirectory` for the existing guarded importer and deleted; raw rows are never stored; upload limit 5 MB (`config.toml`). | Phase 5 ingestion tests; manual step in [ui-testing.md](ui-testing.md) (AppTest cannot drive `st.file_uploader`) |
| Session state | Opaque operator token, a random client token, selection IDs, booleans, and post-action notices (artifact content already persisted). The destination reveal is a boolean toggle; the revealed value is never stored. | `test_click_through…` asserts the document ID is absent from session state |
| Navigation | No query parameters are used; pages are addressed by fixed paths. | `not at.query_params` assertions |
| Errors | `showErrorDetails = "none"`; pages show `AppError` public messages or a generic message (`components.safe_error`); invalid configuration shows field names only. | `test_invalid_configuration_shows_a_safe_message` |
| Untrusted text | Review quotes, sanitized questions, model output and routing notes render through `st.text`/`st.code` or `md_escape`; `unsafe_allow_html` is used once, for a constant stylesheet. | `test_md_escape_neutralises_markdown_links_html_and_latex` |
| Tables, traces, history | Internal IDs, codes, counts, dates, approver IDs; never external review IDs or raw input. Source excerpts are not displayed (explainer bullets are verbatim official text). | page code review |
| Destinations | Masked (`…abcd`, `p***@e***.com`) by default; an authenticated operator may reveal the trusted destination for verification (session re-checked); never logged or persisted. | `test_click_through…` |
| Configuration | Secrets appear only as configured / not configured; no credential forms. | `test_configured_integrations_are_never_shown_as_verified_and_secrets_never_render` (all eight pages scanned for key, token, destination and password-hash values) |
| Evaluations | Read-only view of stored result files (synthetic questions; no canary values). | `test_evaluations_page_reads_existing_results_and_marks_missing` |

**Abuse and cost.** Question submission, *Process* and CSV import are not behind the operator login
(only decisions and delivery are). With the defaults (`RAG_USE_LLM=false`, `WEEKLY_USE_LLM=false`)
they make no LLM calls; with LLM agents enabled each question is bounded by
`LLM_MAX_REQUESTS_PER_RUN`, but an exposed app could still consume Groq credits and fill the queue.
Therefore the **whole application** — not only the Approval Center — must sit behind deployment
authentication before it is reachable by anyone else (see §14).

## 14. Deployment access control requirements (Phase 10)

- The Streamlit app must sit behind authentication before it holds real queue data or approval
  controls. Phase 7 adds an app-level operator login with server-side sessions; for deployment add
  TLS and SSO/OIDC or an authenticating reverse proxy in front of the **entire** app (Phase 8
  audit: submission, processing and CSV import are otherwise unauthenticated), with request rate
  limiting at the proxy. Never expose a public, unauthenticated dashboard holding real customer
  data. Approver identity is recorded per approval.
- The MCP service must enforce bearer auth, keep `ENABLED_TOOLS` unset (send disabled), and keep its
  OAuth routes disabled.
- Secrets in the platform secret store; DB not publicly reachable.
- HTTPS only.

### 14a. Phase 10 prerequisites recorded at the end of Phase 9 (none implemented yet)

1. **Revoke and rotate exposed credentials** before deployment: the Google OAuth client/refresh
   token re-issued on 2026-12-10, the MCP bearer token, the Groq API key, and the local operator
   password hash in `.env`. Treat every value that ever sat in a local `.env` or a terminal as
   exposed.
2. **Secrets** only in the platform secret store (`GROQ_API_KEY`, `MCP_BEARER_TOKEN`,
   `GOOGLE_DOCS_DOCUMENT_ID`, `GMAIL_DRAFT_RECIPIENTS`, `OPERATOR_ACCOUNTS`); never in the image,
   repository, logs or dashboard.
3. **Whole-application access protection** (authenticating proxy or SSO in front of every page),
   because question submission, processing and CSV import are otherwise unauthenticated.
4. **Rate limiting and resource limits** at the proxy and container (requests, upload size, CPU,
   memory); the LLM per-run request cap stays on.
5. **Persistent storage** for the SQLite database and the knowledge index/snapshots on one volume,
   outside the image, with backups.
6. **Reliable scheduling with shared storage**: the scheduler tick must run in the dashboard's
   container (cron process, `deploy/scheduler/`) so it uses the same volume; set
   `WEEKLY_SCHEDULE_PLATFORM` and verify with a `scheduler_runs` row whose
   `trigger_source='scheduler'`.
7. **No public exposure of customer information**: a public demo uses only the labelled
   demonstration database; no real investor questions or contact data.
8. **HTTPS** for the dashboard and the MCP server.
9. **Safe demonstration data**: synthetic questions, historical reviews labelled historical,
   `EXTERNAL_ACTION_MODE=dry_run` (or `disabled`) unless an operator explicitly runs a live action.

Phase 9 did not implement or verify any of these; no claim of production-grade deployment security
is made.

## 15. Workspace note — OneDrive

This repository lives under OneDrive. OneDrive sync can lock or corrupt SQLite files mid-write. The
default `RUNTIME_DATA_DIR` is therefore `%LOCALAPPDATA%\groww-agentic-capstone` on Windows
(`~/.local/share/groww-agentic-capstone` elsewhere), and config refuses a runtime dir inside OneDrive
unless `ALLOW_ONEDRIVE_RUNTIME=true`.
