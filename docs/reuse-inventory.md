# Reuse Inventory

| Field | Value |
|---|---|
| Last updated | 2026-12-07 (Phase 5) |
| Policy | Patterns were **reimplemented**, not copied file-for-file. No `.git`, `.env`, tokens, databases, logs, virtual environments, `node_modules`, build output, raw review stores, or Nutrition/Dubai business logic were copied. |

## Licensing and attribution

| Reference project | License found | Position |
|---|---|---|
| `groww-review-agent` | `pyproject.toml`: `license = { text = "Proprietary" }`; no LICENSE file | Same author's prior coursework. Patterns were reimplemented with attribution in module docstrings. Confirm with the course rules that reusing your own prior work is allowed. |
| `Nutrition Assistant` | No license file found | Phase 3: retrieval/index/embedding/chunking **patterns** reimplemented (see below); no nutrition content, aliases, synonyms, rerank features, or thresholds copied. |
| `dubai-ai-travel-planner` | No license file found | Only the idea of versioned SQL migrations was reimplemented in Phase 2. |
| `mcp-server-4` | MIT (`package.json`) | Used as an external service (Phase 7). Its contract was read; no code copied. |

The Verhoeff and Luhn algorithms are public-domain checksum algorithms; their standard lookup tables
are reproduced in `privacy/detector.py`.

## Adapted modules (Phase 2)

| New destination | Original repository | Original relative path | Adaptations | Domain logic removed | Known limitations |
|---|---|---|---|---|---|
| `src/groww_capstone/privacy/detector.py` | groww-review-agent | `src/groww_pulse/preprocessing/pii.py` | Rewritten as a service: OTP/PIN/CVV cue rule added (the original kept OTPs); Unicode normalisation with span mapping (full-width/Devanagari digits, zero-width chars, Unicode dashes); context-aware number classification (length + prefix + checksum + grouping + context); spaced PAN with cue or upper-case; demat/folio/DP IDs; financial-figure exemptions; `AMBIGUOUS_NUMBER`; nested structure scan/redact; results hold counts only | Name lexicon rules (English-word lexicon) not carried over; only cued names ("my name is …") are detected; URL/address rules dropped (not in scope) | See docs/security.md §11 |
| `src/groww_capstone/privacy/guards.py` | — (new) | — | Seven boundary guards; `SanitizedText` that only guards can create | — | Guards rely on the detector's coverage |
| `src/groww_capstone/logging.py` | groww-review-agent | `src/groww_pulse/logging_setup.py` | Masking-only approach replaced by allowlisted structured events, PII + secret checks per value, suppression of unstructured/exception messages, line-level re-scan, third-party quieting, tracing env defaults | Run-ID context var and text format not carried over | Allowlist must be maintained deliberately |
| `src/groww_capstone/config.py` | groww-review-agent | `src/groww_pulse/config.py` | New fields; `SecretStr`; offline defaults; OneDrive guard; live-mode requirements; safe summary; errors list field names only | Groww-pulse-specific fields (collection, analysis windows) | PostgreSQL URL accepted but backend not implemented |
| `src/groww_capstone/feedback/ingestion.py` | groww-review-agent | `src/groww_pulse/collection/importers.py`, `preprocessing/normalize.py`, `preprocessing/dedupe.py` | Only `reviewId, content, score, at`; privacy guard before any processing; no raw store; no quarantine file (reason counts only); dedupe on sanitized text hash; UUID-aware ID validation; IST dates; historical/live labelling; stale-data flag; single transaction | Play Console profile, JSON/JSONL, encodings other than UTF-8, language/emoji filters, near-duplicate fuzzy matching (rapidfuzz) | No fuzzy near-duplicate detection yet; English/emoji filters deferred to Phase 5 |
| `src/groww_capstone/storage/db.py` | dubai-ai-travel-planner | `src/dubai_planner/storage/repository.py`, `schema.sql`, `schema_v2.sql`, `schema_v3.sql` (versioned schema pattern) | Reimplemented: `schema_migrations` table with SHA-256 checksums, refuse modified migrations, explicit `BEGIN IMMEDIATE` transactions, FK verification, WAL for file DBs | Itinerary/session schema | Single-connection-per-instance design |
| `src/groww_capstone/approvals/binding.py`, `storage/migrations/0001_initial.sql` (approval + ledger tables) | groww-review-agent | `src/groww_pulse/delivery/ledger.py` (ledger keys idea) | Rewritten: per-action, revision-bound authorizations in SQL with immutability, invalidation and uniqueness triggers; destination fingerprints instead of raw destinations | JSONL ledger file, `WeekLock`, `--force` | Workflow/UI is Phase 7 |

## Adapted modules (Phase 3)

| New destination | Original repository | Original relative path | Adaptations | Domain logic removed | Known limitations |
|---|---|---|---|---|---|
| `src/groww_capstone/knowledge/index.py` | Nutrition Assistant | `backend/app/rag/index.py` | Same artifact layout (chunks.jsonl + embeddings.npy + manifest with file hashes, exact cosine); added registry membership and scheme/plan consistency checks, snapshot/offset verification, staging-then-swap rebuild | Nutrition required-field list, notes/table links | Brute-force search (fine at 85 chunks) |
| `src/groww_capstone/knowledge/embeddings.py` | Nutrition Assistant | `backend/app/rag/embeddings.py` | Lazy FastEmbed, BGE query instruction, L2 normalisation; embedder name recorded and enforced; runtime model cache; added a deterministic hashing embedder for tests | — | Single model supported |
| `src/groww_capstone/knowledge/retrieval.py` | Nutrition Assistant | `backend/app/rag/retrieve.py` | BM25 class and dense ∪ lexical candidate pool kept; new financial tokeniser/synonyms; exact pre-scoring metadata filters; weighted or RRF fusion | Population/age/sex/food rerank features, document aliases, follow-up handling, notes expansion, per-document caps, nutrition stopwords/synonyms | Fusion weight not tuned beyond 0.5 |
| `src/groww_capstone/knowledge/chunking.py` | Nutrition Assistant | `backend/app/rag/chunking.py` (idea) | Section-aware deterministic chunks with stable IDs and content hashes; new: atomic blocks, offsets into snapshot text, plan-label provenance, per-source scheme isolation | All nutrition parsing (PDF pages, tables of DRVs, population tags) | Heuristic section detection on HTML |
| `src/groww_capstone/llm/client.py`, `llm/base.py`, `llm/groq_provider.py` | groww-review-agent | `src/groww_pulse/analysis/llm/client.py`, `base.py`, `groq_provider.py` | Structured JSON-schema output, validation + semantic validator, bounded repair, budget; added `guard_llm_request`, output privacy scan, no response cache, no prompt logging, lazy SDK import, normalised errors | Response cache, token-rate limiter, Anthropic provider, prompt registry | Not exercised against the live API (no key) |
| `src/groww_capstone/rag/graph.py` | dubai-ai-travel-planner | `orchestration/langgraph/graph.py`, `state.py` (pattern) | Typed state with an append reducer for the trace, conditional routers, explicit recursion limit; every update passes `guard_agent_state` | Travel nodes, checkpointer | No checkpointing in Phase 3 |
| `src/groww_capstone/rag/grounding.py` | Nutrition Assistant | `backend/app/rag/citations.py` (idea) | Rewritten for financial text: single citation, numbers-with-units, unstated-unit rejection, conditions/exceptions, coverage, wrong-scheme/plan citations | Nutrition citation formats | Coverage is lexical |

New (no reference counterpart): `knowledge/fetcher.py`, `knowledge/extraction.py`, `knowledge/facts.py`,
`knowledge/snapshots.py`, `knowledge/ingestion.py`, `knowledge/coverage.py`, `rag/scope.py`,
`rag/planner.py`, `rag/grading.py`, `rag/drafting.py`, `rag/canonical.py`, `rag/messages.py`,
`rag/models.py`, `llm/fake.py`, migration `0002_official_corpus.sql`, privacy rules v2 additions.

## Phase 4

No reference code was copied or adapted in Phase 4. Patterns re-used from earlier phases' adaptations:
the typed-state + `guard_agent_state` LangGraph pattern (from the Dubai planner, via `rag/graph.py`) for
`investor/graph.py`, and the checksummed migration runner (via `storage/db.py`), which gained an opt-in
foreign-keys-off mode for SQLite's documented table-rebuild procedure. New (no reference counterpart):
`investor/*`, `compliance/reviewer.py`, `storage/investor_queue.py`, `knowledge/pdf_extraction.py`
(uses the `pypdf` library), `rag/topics.py`, `jobs/investor_queue.py`, `jobs/remediate_review_ids.py`,
`jobs/live_llm_smoke.py`, migration `0003_investor_queue.sql`, `app/pages/1_Investor_Queue.py`.
The Dubai `checkpoint.py` serializer (planned below) was **not** adopted: the investor graph uses no
checkpointer (lease-based recovery instead).

## Adapted modules (Phase 5)

Patterns from `groww-review-agent` were re-implemented (no file copied; no raw stores, delivery
workflow, secrets, databases, caches or generated artefacts imported). Reference repo unchanged
(`git status` clean before and after).

| New destination | Original repository | Original relative path | Adaptations | Domain logic removed | Known limitations |
|---|---|---|---|---|---|
| `feedback/themes.py` | groww-review-agent | `src/groww_pulse/analysis/themes.py`, `analysis/ranking.py` | Discover → assign → code-computed counts; unknown/duplicate IDs rejected; "other" never ranked. New: deterministic explainable lexicon proposer (offline default), primary-assignment gate, ≥ 2-review themes, count/low-rating/key ranking, guarded shared-budget Groq path | TF-IDF/KMeans fallback, stratified sampling, batch assignment, score = count × (1 + low share) | Lexicon tuned on the 73 historical reviews |
| `feedback/quotes.py` | groww-review-agent | `src/groww_pulse/analysis/quotes.py` | Code-only selection; whole-sentence spans; one per top theme then round-robin; each review once; fail-closed < 3; re-verification. New: abbreviation-aware sentence ends, injection/URL/placeholder exclusion, normaliser-stability check, stored-hash provenance | TF-IDF representativeness, thumbs-up ranking, raw-store provenance (no raw store exists) | Provenance proven against stored sanitized text only |
| `feedback/actions.py` | groww-review-agent | `src/groww_pulse/analysis/actions.py` | One action per top theme; numbers and quote marks rejected; bounded repair. New: evidence-triggered code-owned variants, evidence review IDs per action, advice-language rejection | Owner-area field, verb-opener heuristic | Variants exist for the nine lexicon areas (+ a generic evidence-linked variant) |
| `feedback/pulse.py` | groww-review-agent | `src/groww_pulse/report/render.py` | Fixed template; verbatim quotes with ellipses outside; detail levels drop optional metadata only. New: historical/live labels, confusion and not-yet-connected investor-question sections | Audit marker line, plain-text twin rendering, synthetic banner | — |
| `feedback/reviewer.py` (pulse part) | groww-review-agent | `src/groww_pulse/report/validators.py` | Word limit, 3/3/3, verbatim rendering, numbers-computed, PII scan. New: recount vs assignments, double counting, ranking, labels, advice language (reuses `compliance.reviewer._language`) | — | — |
| `feedback/selection.py` | groww-review-agent | `src/groww_pulse/preprocessing/dedupe.py`, `normalize.py` (ideas) | Near-duplicate key over sanitized text; opaque internal IDs only. New: dataset revision hash, IST week selection, live-only reads, stale detection | Fuzzy matching (rapidfuzz), language filters | Exact-key near-duplicates only |

New (no reference counterpart): `feedback/confusion.py`, `feedback/explainer.py` (reuses Phase 3
retriever and drafting units), `feedback/graph.py` (typed-state LangGraph pattern via `rag/graph.py`),
`feedback/service.py`, `feedback/previews.py`, `feedback/views.py`, `feedback/runtime.py`,
`storage/weekly.py`, migration `0004_weekly_feedback.sql`, `jobs/weekly.py`,
`app/pages/2_Weekly_Feedback.py`, `eval/run_weekly_eval.py`.

## Planned reuse (not yet adapted)

| Phase | Source | Path | Plan |
|---|---|---|---|
| — | — | — | (Phase 7 items moved to the Phase 7 section below) |

## Phase 6

No code was adapted from the reference repositories in Phase 6. Question grouping reuses this
project's own FastEmbed BGE embedder (Phase 3); canonical reuse reuses this project's grounding
validator and compliance reviewer.

## Phase 7

| Source (read-only) | Path | Adapted into | What was adapted | Not copied |
|---|---|---|---|---|
| groww-review-agent | `src/groww_pulse/delivery/contract.py` | `delivery/contract.py` | Tool allowlist with `gmail_send_email` forbidden, `REQUIRED_INPUTS` contract evaluation of `tools/list` | Errors module, dataclass layout |
| groww-review-agent | `src/groww_pulse/delivery/mcp_client.py` | `delivery/mcp_client.py` | Handshake-only bounded retries, never retrying `tools/call`, strict success/failure/unknown result classification, safe excerpts | The `mcp` SDK dependency (re-implemented minimal JSON-RPC over httpx), anyio session plumbing, auth probe |
| groww-review-agent | `src/groww_pulse/delivery/ledger.py` | `delivery/gateway.py` + migration 0006 `external_executions` | Reserve-before-call, `unknown` blocks replay until operator reconciliation | JSONL ledger file, week lock (replaced by per-authorization DB constraints) |
| mcp-server-4 | `src/mcp/tools/registry.ts`, `src/validation/schemas.ts`, `src/errors/*`, `src/http/auth.ts` | `delivery/contract.py`, `delivery/mcp_client.py`, test fake server | Exact tool names, strict input schemas, result envelope, error codes, bearer-auth behaviour (read for contract only) | Any server code; no server change was made |
| mcp-server-4 | `railway.toml`, `Dockerfile` (Phase 10) | `railway.toml`, `Dockerfile` | Railway Dockerfile builder, health-check path and on-failure restart policy; volume mounted in service settings, not via `VOLUME` | Node build stages, token-store path |

No credentials, tokens, `.env` files or `tokens.json` contents were read or copied.
