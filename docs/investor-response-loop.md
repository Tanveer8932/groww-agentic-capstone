# Investor Response Loop (Phase 4)

Status: **implemented and tested offline** (deterministic path). Live-model (Groq) behaviour is
**not validated** — no key was configured and no live request was made. Every reply is a draft
**awaiting human review**; the approval/edit workflow is Phase 7.

## 1. Three agents, one LangGraph workflow

| Agent | Module | Responsibility | May NOT |
|---|---|---|---|
| 1. Orchestrator | `investor/orchestrator.py` | Accept only `SanitizedText`; classify; decide financial scope (deterministic `rag.scope`); detect unsupported topics; identify scheme/plan requirements; route to RAG, refusal, clarification, or fallback; report unavailable knowledge | Let an LLM override a deterministic refusal (the optional LLM is consulted only for an in-scope question with no recognised topic, from a closed topic list, and the scheme/plan rules are re-applied to its proposal) |
| 2. Agentic RAG | `rag/graph.py` (Phase 3 subgraph) | Retrieval planning, canonical-explainer lookup interface, approved source selection, hybrid retrieval, scheme/plan filtering, evidence grading, query refinement (≤ 2 retries), grounded drafting, claim evidence, provenance, honest fallback | Approve or deliver its own output — its result is an *unapproved candidate* |
| 3. Compliance reviewer | `compliance/reviewer.py` | Independent verdict on every candidate (factual, refusal, clarification, fallback): responsiveness, topic, scheme/plan, grounding, relationships, units, conditions, dates, citation, sentence limit, advice/comparison/returns, privacy, routing-note separation | Approve anything; an optional LLM second opinion can only add warnings |

The Phase 3 subgraph was extended, not rewritten: `RagRunOptions` (remaining retry budget, topic
override, excluded chunk IDs, deterministic-only) and two extra outputs on `RagRun` (graded
evidence IDs, searched source IDs). Default behaviour is unchanged (dev set 43/43).

## 2. Graph (`investor/graph.py`)

```
intake → orchestrate ─┬─(rag)──────────▶ rag_agent ──┐
                      ├─(refuse)───────▶ refuse ─────┤
                      ├─(clarify)──────▶ clarify ────┤
                      └─(unsupported/unavailable)─▶ fallback
                                                     ▼
            ┌────────────────────────────────── review ──(pass)──────────▶ finalize → END
            │                                      ├─(refuse)────────▶ refuse ──▶ review
            │ (revise; ≤ 1 regeneration;           ├─(clarification)─▶ clarify ─▶ review
            │  budget left)                        └─(insufficient / revise exhausted)─▶ fallback ─▶ review
            └──────── regenerate ──▶ rag_agent
   failed review of a code-owned outcome after an earlier failure ──▶ finalize_fallback → END
```

Routes actually executed in tests and the real-corpus evaluation:

* `intake → orchestrate → rag_agent → review(pass) → finalize` (factual answers);
* `… → refuse → review(pass) → finalize` (advice, suitability, comparison, performance, return
  calculation, prompt injection, account-specific/PII);
* `… → clarify → review(pass) → finalize` (scheme not named, plan not named, two schemes, both plans);
* `… → fallback → review(pass) → finalize` (unsupported tax/nomination/account-service topics,
  unavailable index);
* `… → rag_agent → review(revise) → regenerate → rag_agent → review(pass) → finalize`
  (test: an application-amount draft for a SIP question is replaced by the Min SIP field);
* `… → rag_agent → review(revise) → regenerate → rag_agent → review(revise) → fallback →
  review(pass) → finalize` (real-corpus fresh item f08, and a forced-failure test);
* `… → finalize_fallback` (forced test where every review fails).

### Budgets (global per question, never nested)

| Budget | Default | Enforcement |
|---|---|---|
| Retrievals | `1 + MAX_RETRIEVAL_RETRIES` = 3 across **all** RAG runs | the regeneration receives only the remaining retries; with none left the graph falls back (`test_global_retrieval_budget_is_enforced_across_agents`) |
| Reviewer-driven regenerations | 1 (`MAX_REVIEWER_REVISIONS`) | counter in state; checked before `regenerate` |
| Review rounds | ≤ 3 | first candidate, regenerated candidate, code-owned terminal |
| LLM requests | `LLM_MAX_REQUESTS_PER_RUN` (6) for all agents together | one `StructuredLlmClient` per question shared by orchestrator, RAG, and reviewer (`test_global_provider_budget_is_enforced_across_agents`) |
| Graph steps | recursion limit 20 (longest path is 10 nodes) | LangGraph backstop (`test_no_infinite_loops_when_every_review_fails`) |

## 3. Typed shared state

`InvestorGraphState` (TypedDict) holds: question ID, sanitized question, orchestrator decision
(`OrchestratorDecision`: route, category, reason, intent, topic, facet, scheme, plan, requirements,
LLM-hint status), last retrieval plan, candidate (a validated `RagResult`), candidate origin,
evidence chunk IDs, searched source IDs, reviewer results per round (`ReviewerResult`), retrieval
attempts, reviewer revisions, LLM request count, safe error codes, fallback reason, terminal
result, and the decision trace (`StageEvent`: stage, decision code, codes, counts, source and chunk
IDs). **Every node update passes `guard_agent_state`**; sanitized text is re-validated by
`guard_investor_question` inside nodes rather than carried as an object. No prompts, provider
payloads, raw model output, or reasoning are stored. **No checkpointer** is used: recovery is by
queue lease (below); each run is re-executed from the start, so there is no checkpoint data to
protect.

## 4. Question lifecycle (`storage/investor_queue.py`, `investor/service.py`)

```
pending ──claim (lease)──▶ processing ──complete (one transaction)──▶ awaiting_human_review ──(Phase 7)──▶ approved | rejected
   ▲                          │   │
   └── retryable failure ─────┘   └── attempts exhausted (3) ──▶ failed + explicit fallback draft
   └── lease expired (crash) ── recover_abandoned
```

* **Intake** (`InvestorQueueService.submit`): `guard_investor_question` runs **before** anything
  is persisted. Identifier-only or ambiguous input is rejected and never stored (result carries
  category counts only). Accepted questions get an opaque `qst_…` ID, an `occ_…` occurrence ID,
  UTC `received_at`, the **Asia/Kolkata ISO week**, and an explicit origin
  (`synthetic_fixture`, `user_submitted`, `imported`).
* **Double submission**: an explicit idempotency key, or a random per-session client token +
  sanitized-text hash + 10-minute bucket, maps to one opaque `submission_key` (SHA-256); a repeat
  returns the existing question. Without a key every submission is a separate genuine occurrence —
  similar or identical text is **never merged** (counting genuine repeats is Phase 6's job).
* **Concurrency**: claim is `UPDATE … WHERE status='pending'` inside `BEGIN IMMEDIATE`; completion
  re-checks the lease owner in the same transaction. Test: 4 threads on separate connections →
  exactly 1 draft.
* **Atomicity**: draft, revision, claim evidence, all review rounds and findings, processing-run
  record, and question status are written in one transaction (test injects a CHECK failure → no
  draft rows remain; the question returns to `pending`).
* **Failure**: provider errors are absorbed inside the agents (deterministic fallbacks). Any other
  exception releases the question for retry; at the 3rd attempt an explicit code-owned fallback
  draft is created and the question is `failed` — nothing stays in `processing`.
* **Restart recovery**: `recover_abandoned` returns expired leases to `pending` and marks their run
  `abandoned`; a late worker whose lease was recovered gets `LeaseLostError`.
* **History**: DB triggers make approved/rejected questions immutable, make drafts' decisions
  final (only `→ superseded`), make draft revisions append-only, and make a question's identity
  columns (text, time, week, origin) immutable.

## 5. Draft persistence

| Kind | Body | Required metadata |
|---|---|---|
| `factual` | ≤ 3 sentences, evidence-verbatim (+ attribution scaffolding) | exactly 1 citation (registered, verified source revision), `sources_last_updated` → "Last updated from sources: YYYY-MM-DD" footer, claim evidence (chunk, source revision, offsets) |
| `refusal` | code-owned message | refused intent; optional verified educational link |
| `clarification` | code-owned message | reason code, options |
| `insufficient_evidence` | code-owned fallback naming the documents actually searched (or "No document was searched") | reason, documents searched, retrieval attempts, optional verified educational link (never for an unsupported topic) |

Also stored per revision: topic, scheme, plan, effective date (only if the cited text states it),
retrieval attempts, reviewer revisions, generation (`rag_agent` / `code_owned`), processing run ID,
reviewer verdict, and the **internal routing note** (codes; never part of `customer_text`).
Drafts start `in_review`. Creating a draft never triggers MCP, Google Docs, or Gmail — reply drafts
cannot even be the target of an external-action authorization (`ApprovalAction` forbids it).

## 6. Connection to the weekly loop (Phase 6)

Each question records scheme ID, plan, normalized factual intent (facet, e.g.
`minimum_investment.sip`), topic, received time, IST ISO week, `frequency_eligible`, occurrence ID,
and, since Phase 6, the orchestrator's `scope_category` and `route`.

Not counted:

* privacy-rejected input (never stored);
* duplicate submissions (no new row);
* retries (no new row);
* prompt-injection and account-specific questions;
* advice, comparison, returns, out-of-scope and unsupported-topic questions (Phase 6 scope filter);
* failed processing;
* synthetic fixtures, unless a labelled demonstration requests them.

Semantic grouping and the five-question trigger: [question-frequency-analysis.md](question-frequency-analysis.md).

**Canonical reuse (direction B).** Before fresh retrieval, the RAG agent's `canonical_lookup` asks
`rag/canonical_reuse.py` whether an approved, current, applicable canonical explainer answers the
question. An accepted reuse returns a single-source factual candidate with zero fresh retrieval.
The independent reviewer re-validates it. If the reviewer rejects it, the graph regenerates with
fresh retrieval only (`RagRunOptions.allow_canonical=False`) within the same global budget. Each
lookup is logged in `canonical_reuse_log`. A reused draft has `generation = canonical_reuse`.
Details: [bidirectional-integration.md](bidirectional-integration.md).

## 7. Interfaces

```powershell
.\.venv\Scripts\python -m groww_capstone.jobs.investor_queue submit --question "..." [--origin user_submitted] [--idempotency-key K]
.\.venv\Scripts\python -m groww_capstone.jobs.investor_queue process --question-id qst_...
.\.venv\Scripts\python -m groww_capstone.jobs.investor_queue process-pending
.\.venv\Scripts\python -m groww_capstone.jobs.investor_queue list | show-draft | findings | trace --question-id qst_...
.\.venv\Scripts\python -m groww_capstone.jobs.investor_queue eligible --week 2026-W50 [--include-synthetic]
.\.venv\Scripts\python -m groww_capstone.jobs.investor_queue smoke     # offline; in-memory DB; real index
.\.venv\Scripts\python -m groww_capstone.jobs.live_llm_smoke [--confirm-live]   # live Groq: opt-in only
```

Streamlit: `app/pages/1_Investor_Queue.py` — submit (form clears on submit; text never echoed),
process, queue metadata, terminal result, customer-facing text, citation, footer, reviewer flags,
routing note (separate expander), execution stages. No approve/reject/send controls.

## 8. Known limitations

* Live LLM paths (planner, drafter, topic hint, second-opinion reviewer) are tested only with a
  deterministic fake provider.
* Responsiveness is lexical/rule-based; KYC-document questions can fall back when the drafted
  sentence is about KYC but not about documents (fresh item f08).
* Scheme TER questions fall back (unit not stated on the page; the KIMs that state it are blocked
  by their host's robots.txt 403).
* One agent draft per question; human edits/approval are Phase 7.
