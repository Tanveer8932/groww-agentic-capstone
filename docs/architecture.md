# Architecture — Groww Agentic Capstone

| Field | Value |
|---|---|
| Status | v2 (Phase 3). Sections marked **[Implemented]** exist in code and tests; **[Planned]** sections are design only. Phase 3 detail: [agentic-rag.md](agentic-rag.md), [source-registry.md](source-registry.md) |
| Last updated | 2026-12-07 (Phase 6: bidirectional integration — see bidirectional-integration.md, question-frequency-analysis.md) |

## 0. Key distinctions

| Distinction | Rule in this system |
|---|---|
| **Untrusted vs sanitized input** | Anything from a CSV, a user, an LLM, or a human edit is untrusted `str`. It becomes trusted only by passing a privacy guard, which returns `SanitizedText`. Models use `SafeText`, which rejects detectable PII at construction |
| **Agent planning vs deterministic validation** | LLM agents propose plans, drafts, themes, and labels. Code decides: sentence count, citation count, URL allowlist, numbers-in-evidence, advice patterns, PII, word limits |
| **Content approval vs external action authorization** | A human approving a pulse/reply/explainer revision (content approval) does **not** authorize any Docs append or Gmail draft. Each external action needs its own authorization bound to the exact revision, hash, and destination |
| **Draft generation vs external execution** | Generating a draft writes only to our DB. External execution happens only in the executor (Phase 7), only with a valid authorization, only in `live` mode |
| **Historical vs current review data** | Every review row carries `dataset_kind` (`historical` / `live`). Historical runs require an explicit as-of week and are labelled "Historical dataset" in every output |

## 1. System context

```mermaid
flowchart LR
    Investor([Investor question - untrusted]) --> App
    CSV([Play review CSV - untrusted]) --> App
    Operator([Operator / approver]) <--> App
    subgraph App[groww-agentic-capstone]
      UI[Streamlit UI]
      Jobs[CLI jobs / weekly job]
      Core[Graphs + services]
      DB[(SQLite / PostgreSQL)]
    end
    Sched([External scheduler: GitHub Actions or Railway cron]) --> Jobs
    Core -->|sanitized prompts only| Groq[(Groq LLM API)]
    Core -->|authorized payloads only| MCP[mcp-server-4]
    MCP --> GDocs[(Google Docs)]
    MCP --> Gmail[(Gmail drafts)]
    Sources[(Approved official source snapshots)] --> Core
```

## 2. Component architecture

```mermaid
flowchart TB
    subgraph Boundary[Privacy boundary - groww_capstone.privacy]
      Guards[guards.py: question, review, state, llm, log, mcp, human-edit]
      Detector[detector.py: detect / redact / validate nested]
    end
    subgraph Foundation[Implemented in Phase 2]
      Config[config.py]
      Log[logging.py]
      Err[errors.py]
      Models[models/*]
      Storage[storage/*: Database, migrations, repositories]
      Ingest[feedback/ingestion.py]
      Windows[feedback/windows.py]
      Registry[knowledge/source_registry.py]
      Binding[approvals/binding.py]
    end
    subgraph Planned[Planned]
      RAG[knowledge: snapshots, chunking, embeddings, index, retrieve]
      Investor[investor: queue, classifier, similarity]
      Compliance[compliance: reviewer, validators, policy]
      Graphs[graphs: investor_graph, weekly_graph, state, checkpoint]
      Approvals[approvals: service]
      Delivery[delivery: contract, mcp_client, executor]
      LLM[llm: groq client with structured output]
      Jobs[jobs: weekly, process_queue]
    end
    Ingest --> Guards --> Storage
    Investor --> Guards
    Graphs --> Guards
    LLM --> Guards
    Delivery --> Guards
    Log --> Guards
```

### Module status

| Module | Status |
|---|---|
| `config`, `errors`, `logging`, `timeutils` | **Implemented** |
| `privacy` (detector, guards) | **Implemented** |
| `models` (all foundation models) | **Implemented** |
| `storage` (SQLite, migrations, repositories) | **Implemented** (PostgreSQL planned) |
| `feedback.ingestion`, `feedback.windows` | **Implemented** |
| `knowledge` (registry, fetcher, extraction, facts, snapshots, ingestion, chunking, embeddings, index, retrieval, coverage) | **Implemented** (Phase 3; reconstructed corpus) |
| `rag` (scope, planner, grading, drafting, grounding, canonical lookup, LangGraph subgraph) | **Implemented** (Phase 3; deterministic path tested; live LLM unvalidated) |
| `llm` (provider protocol, guarded structured client, Groq provider, fake provider) | **Implemented** (Phase 3; no live calls made) |
| `approvals.binding` | **Implemented** (hashing/fingerprints/IDs only; no approval workflow) |
| `investor` (orchestrator, graph, service, drafts, runtime), `compliance.reviewer`, `storage.investor_queue`, `knowledge.pdf_extraction` | **Implemented** (Phase 4; offline; live LLM unvalidated) — see investor-response-loop.md, compliance-reviewer.md |
| `feedback` (selection, themes, confusion, quotes, actions, pulse, explainer, reviewer, graph, service, previews, views), `storage.weekly`, `jobs.weekly` | **Implemented** (Phase 5; offline deterministic; Groq path fake-tested only) — see weekly-feedback-loop.md |
| `feedback.question_frequency`, `feedback.integration_views`, `rag.canonical_reuse`, `storage.question_frequency`, `jobs.questions`, `jobs.canonical`, `jobs.bidirectional_demo` | **Implemented** (Phase 6; offline; reuse verified with isolated approval fixtures) |
| `graphs` (package), `delivery` | **Planned** (package docstring only; the weekly graph lives in `feedback.graph`) |

## 3. Investor response LangGraph [Implemented — Phase 4; authoritative description in investor-response-loop.md. The diagram below is the Phase 2 design, kept for reference]

```mermaid
stateDiagram-v2
    [*] --> sanitize_input
    sanitize_input --> privacy_rejection: unsafe / ambiguous
    sanitize_input --> classify
    classify --> refusal_draft: advice / recommendation / comparison / returns
    classify --> explainer_lookup: factual
    explainer_lookup --> draft_reply: applicable approved explainer
    explainer_lookup --> plan_retrieval: none
    plan_retrieval --> retrieve
    retrieve --> grade_evidence
    grade_evidence --> draft_reply: sufficient
    grade_evidence --> rewrite_query: insufficient and retries < MAX_RETRIEVAL_RETRIES
    rewrite_query --> retrieve
    grade_evidence --> fallback_draft: insufficient and retries exhausted
    draft_reply --> review
    review --> revise: fixable and revisions < cap
    revise --> review
    review --> awaiting_approval: passed
    review --> fallback_draft: failed after cap
    refusal_draft --> awaiting_approval
    fallback_draft --> awaiting_approval
    privacy_rejection --> [*]
    awaiting_approval --> [*]
```

`recursion_limit` is set on every invocation. **As built (Phase 4):** three agents (orchestrator,
Agentic RAG subgraph, independent reviewer), at most one reviewer-driven regeneration within a global
retrieval and LLM budget, and **no checkpointer** — crash recovery is by queue lease and idempotent
re-execution, so no graph state is persisted (only a safe stage trace).

## 4. Weekly feedback LangGraph [Implemented — Phase 5; authoritative description in weekly-feedback-loop.md]

`feedback/graph.py`: initialize → select_period → load_reviews → validate_sufficiency
(→ persist when insufficient) → discover_themes → assign_reviews → rank_themes → detect_confusion →
select_quotes → propose_actions → compose_pulse → retrieve_evidence → generate_explainer → validate
(→ one bounded repair of LLM-proposed actions) → persist → approval_gate → END. The run always stops
at the approval gate and never executes an external action. Phase 6 inserted `analyse_questions`
after `load_reviews`; the pulse carries the computed recurring-investor-question section (see
bidirectional-integration.md).

## 5. Agent responsibilities

| Agent | Proposes (LLM) | Deterministic checks that decide |
|---|---|---|
| Orchestrator / classifier | Intent label, scheme hint | Rule-first refusal patterns; label must be in enum |
| Retrieval planner | Sub-queries, source categories, scheme filter | Sources restricted to the registry; retry budget |
| Evidence grader | Relevance judgement | Score thresholds, scheme match, required fact present in chunk, source verified and fresh |
| Drafter | ≤ 3 sentences with one citation | Sentence count, one citation, URL allowlisted, every number appears in the cited chunk |
| Compliance reviewer | Second-opinion flags | Advice/comparison/returns patterns, PII guard, citation validation (blocking) |
| Theme Clustering Agent (Phase 5) | Themes, primary assignments (lexicon offline; Groq optional) | Known review IDs only, one primary theme each, ≤ 5 themes with ≥ 2 reviews, counts from persisted assignments |
| Quote selector | — (code only) | Verbatim substring of a quote-eligible review |
| Weekly Pulse Agent: actions (Phase 5) | 3 proposals | Exactly 3, one per top theme, evidence ⊆ theme members, no numbers/quote marks/advice |
| Canonical Explainer Agent (Phase 5) | ≤ 6 extractive bullets | Exactly 2 verified, fresh, relevant official sources; claim evidence; conditions; scheme/plan identity; pending only |

## 6. Agentic RAG retrieval planning [Implemented — Phase 3; authoritative detail in agentic-rag.md]

1. **Explainer first:** look up approved, current canonical explainers matching scheme + topic.
2. **Plan:** decompose the question; choose scheme, source category (scheme information document, key
   information memorandum, factsheet, regulator FAQ), and lexical/dense weights.
3. **Retrieve:** hybrid BM25 + FastEmbed dense, reciprocal rank fusion, filtered by plan metadata.
4. **Grade:** evidence sufficiency check (§7).
5. **Retry:** if insufficient, rewrite the query or widen the source categories; at most
   `MAX_RETRIEVAL_RETRIES` (default 2, hard max 3).
6. **Fallback:** a polite message naming the documents searched; no facts asserted.

Every decision (plan, sources, grades, retries) is recorded in state for traceability.

## 7. Evidence sufficiency checks [Implemented — Phase 3; see agentic-rag.md §5]

Evidence is sufficient only if **all** hold:
- dense score ≥ `RETRIEVAL_MIN_SCORE` (a weak floor — measured not to separate relevant from
  off-corpus evidence) plus lexical coverage for unrecognised topics;
- chunk belongs to the question's scheme (or a scheme-agnostic regulator document when appropriate);
- the source revision is `verified` and not stale;
- the chunk contains the requested fact type (e.g. a percentage near "exit load");
- the source URL passes the registry allowlist.

## 8. Bounded retrieval retry strategy [Implemented — Phase 3; see agentic-rag.md §6]

| Attempt | Action |
|---|---|
| 0 | Planned query, planned sources |
| 1 | Rewritten query (synonyms, scheme name normalised) |
| 2 | Widened source categories within the same scheme |
| > max | Stop → fallback draft |

Retries are counted in state; the graph router refuses to loop past the cap; `recursion_limit` is a
second guard.

## 9. Typed shared state [Implemented — Phase 4 as `InvestorGraphState`; see investor-response-loop.md §3]

`InvestorState` (TypedDict with reducers) holds only sanitized data: `question_id`,
`question_text: SanitizedText value`, `intent`, `plan`, `retrieval_attempts`, `evidence` (chunk IDs +
scores, not full documents), `grades`, `draft`, `review_findings`, `outcome`. It is created only
through `privacy.guards.guard_agent_state`, which rejects any detectable PII.

## 10. Canonical explainer reuse strategy [Implemented — Phase 6 (isolated-test verified); approval Phase 7]

- Explainers are stored with exactly 2 source links bound to specific `source_revisions`, plus
  claim-level evidence (`explainer_claims`) and origin (`review_confusion` / `recurring_questions`
  / `both`). Every produced explainer is `in_review` (pending).
- `rag/canonical_reuse.py` (`SqliteCanonicalReuse`) runs inside the RAG `canonical_lookup` node
  **before** source selection and retrieval. It requires: approved status; a content approval bound
  to the exact revision and SHA-256; a re-rendered hash match; two registered, verified, current,
  fresh sources; claim evidence; and topic, scheme, plan, facet and qualifier applicability. It
  returns a single-source, ≤ 3-sentence candidate, so retrieval is skipped.
- The reply cites the explainer's **original official source**, never the explainer. The
  independent reviewer re-validates it; a failure falls back to fresh retrieval.
- See canonical-explainers.md and bidirectional-integration.md.

## 11. Question-frequency detection [Implemented — Phase 6; see question-frequency-analysis.md]

- Exact partition (topic, facet, scheme, plan) **and** equal answer-changing qualifiers **and**
  (identical normalised text or BGE cosine ≥ 0.85; ≥ 0.90 in the `general` partition), with
  complete linkage.
- Groups are per IST ISO week (`question_frequency_analyses` / `question_group_results`, schema v5;
  the v1 `question_frequency_groups` table is unused).
- Groups with ≥ 5 distinct occurrences feed the pulse.
- The threshold was calibrated on a labelled **synthetic** dev paraphrase set and checked on a
  holdout set (0 incorrect merges).

## 12. Database design [Implemented — schema v5 (0005 bidirectional, additive: question `scope_category`/`route`, `question_frequency_analyses`, `question_group_results`, weekly-run question identity + analysis link, explainer origin + question group refs, `weekly_explainer_topics`, `canonical_reuse_log`, append-only/immutability triggers; 0004 weekly loop: rebuilt `weekly_runs` lifecycle/identity, theme memberships with primary uniqueness, run reviews, confusions, pulse/explainer metadata, explainer claims and outcomes, weekly reviewer findings; 0002 source provenance; 0003 investor queue lifecycle, leases, processing runs, draft metadata, claim evidence, reviewer results, supplemental-source provenance, data-remediation audit)]

```mermaid
erDiagram
    sources ||--o{ source_revisions : has
    review_imports ||--o{ reviews : produced
    weekly_runs ||--o{ themes : has
    themes ||--o{ theme_reviews : links
    reviews ||--o{ theme_reviews : links
    weekly_runs ||--o{ weekly_pulses : revisions
    weekly_pulses ||--o{ pulse_quotes : has
    reviews ||--o{ pulse_quotes : quoted
    weekly_pulses ||--o{ pulse_action_ideas : has
    themes ||--o{ pulse_action_ideas : about
    question_frequency_groups ||--o{ investor_questions : groups
    question_frequency_analyses ||--o{ question_group_results : groups
    weekly_runs }o--|| question_frequency_analyses : analysed_by
    weekly_runs ||--o{ weekly_explainer_topics : attempts
    canonical_explainers ||--o{ canonical_reuse_log : reused_in
    investor_questions ||--o{ canonical_reuse_log : lookups
    investor_questions ||--o{ reply_drafts : has
    reply_drafts ||--o{ reply_draft_revisions : revisions
    sources ||--o{ reply_draft_revisions : cited
    reply_draft_revisions ||--o{ reviewer_findings : checked
    canonical_explainers ||--o{ explainer_sources : cites
    sources ||--o{ explainer_sources : cited
    approval_records ||--o{ approval_records : "authorizes after content approval"
    approval_records ||--o| execution_ledger : executes
```

Key constraints:
- `reviews.external_review_id` and `reviews.text_sha256` (hash of **sanitized** text) are unique.
- `reviews.dataset_kind` ∈ {historical, live}; ratings 1–5; word count > 0.
- `weekly_pulses.word_count ≤ 250`; `canonical_explainers.bullet_count ≤ 6`; `themes.rank` 1–5.
- `approval_records`: binding columns immutable (trigger); one active approval per binding
  (partial unique index); new content revisions invalidate older approvals (triggers).
- `execution_ledger.execution_id` primary key and `approval_id` unique → no duplicate execution.
- Migrations are versioned SQL files with recorded SHA-256 checksums; a changed applied migration is
  refused.

## 13. Privacy trust boundaries [Implemented]

```mermaid
flowchart LR
    U[Untrusted text] -->|guard_review_text / guard_investor_question: redact or reject| S[SanitizedText]
    S --> DB[(DB)]
    S -->|guard_agent_state| State[Agent state]
    State -->|guard_llm_request| LLM[Groq]
    LLM -->|untrusted output| V[Validators + SafeText]
    V -->|guard_human_edit| Rev[New revision]
    Rev -->|guard_mcp_payload| MCP[MCP]
    Any[Any log call] -->|guard_log_fields: allowlist + scan| Logs[Logs]
```

## 14. Compliance enforcement [Implemented — Phase 4; see compliance-reviewer.md]

Input guard (deterministic scope router refuses advice/suitability/comparison/performance/returns/
injection/account-specific before retrieval), independent output reviewer (deterministic layer decides;
optional LLM second opinion adds warnings only). Re-running the validators on human edits is Phase 7.
This enforces the assignment's facts-only policy; it is not a legal certification.

## 15. Human approval state machine [Implemented — Phase 7; see human-approval.md]

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> in_review: validators pass
    in_review --> content_approved: human approves revision r (content approval)
    in_review --> rejected
    content_approved --> draft: human edit (new revision; approvals invalidated)
    content_approved --> action_authorized: human authorizes action A to destination D for revision r
    action_authorized --> executing: executor reserves unique execution_id
    executing --> executed: MCP success
    executing --> unknown: ambiguous result (no auto-retry)
    executing --> failed: MCP error
    action_authorized --> invalidated: edit / destination change
```

## 16. MCP execution boundary [Implemented — Phase 7; see mcp-integration.md]

- Tool allowlist: `google_docs_append_content`, `gmail_create_draft`. `gmail_send_email` blocked before
  network I/O.
- Before any call: valid authorization, recomputed content hash and destination fingerprint match,
  `guard_mcp_payload` passes, ledger reservation succeeds (unique `execution_id`).
- `tools/call` is never retried automatically; ambiguous outcomes become `unknown` and need manual
  reconciliation.
- `EXTERNAL_ACTION_MODE` defaults to `disabled`; `dry_run` records ledger rows without calling MCP.

Phase 7 implementation: `approvals/{auth,artifacts,validation,service}.py`,
`delivery/{contract,mcp_client,payloads,gateway,smoke}.py`, migration 0006 (`operator_sessions`,
`operator_auth_events`, `revision_edits`, approval payload/manifest/expiry/channel columns,
`external_executions` with a transition trigger and a live-once partial unique index). The UI
(`app/pages/3_Approval_Center.py`) and CLI (`jobs/approvals.py`) share the service. Only
`DeliveryGateway` invokes MCP tools; agents never do.

## 16a. User interface [Implemented — Phase 8; see ui-guide.md]

`app/streamlit_app.py` declares `st.navigation` over eight pages in `app/views/` (Overview, Investor
Queue, Weekly Pulse, Canonical Library, Approval Center, Official Sources, Evaluations, Settings).
Pages hold no business rules: they call `InvestorQueueService`, `WeeklyFeedbackService`, the Phase 5/6
read models, `ApprovalService` and `DeliveryGateway`. `groww_capstone.ui.readmodels` adds read-only
SELECTs (dashboard counts, approval listings, source registry view, evaluation catalogue,
integration-health states); `ui.components` centralizes safe rendering; `ui.runtime` caches the index
per index directory. Demonstrations use an isolated database selected with `DATABASE_URL` and marked
by a `<db>.demo.json` file (`jobs.ui_demo prepare`). No migration was added (schema stays v6).

## 17. Failure and retry handling

| Failure | Handling |
|---|---|
| Transient LLM error | Node retry policy (bounded), then fallback |
| Invalid LLM JSON | One repair attempt, then fallback |
| Insufficient evidence | Bounded retrieval retries, then honest fallback |
| Privacy detection | Redact (reviews, questions) or reject (state, prompts, edits, payloads) |
| Ambiguous PII | Reject |
| DB error | Transaction rollback; typed `StorageError` with safe message |
| MCP ambiguous | `unknown`, no retry, operator reconciles |

## 18. Deployment architecture [Planned — Phase 10]

Proposed: one Railway project with a Streamlit service (Docker), a cron service running
`python -m groww_capstone.jobs.weekly`, and persistent storage (Railway PostgreSQL shared by both
services, or a single service with a volume + SQLite). The existing `mcp-server-4` runs as a separate
Railway service with bearer auth and `ENABLED_TOOLS` unset. Nothing is provisioned in Phase 2.

## 19. Weekly scheduling strategy [Implemented — Phase 9; trigger configured in Phase 10]

An idempotent tick (`python -m groww_capstone.jobs.scheduler tick`, `scheduling/weekly.py`) is run by
an external trigger. It resolves the latest due slot (default Monday 09:00 Asia/Kolkata), targets the
previous complete IST ISO week, claims one `scheduler_runs` row per slot (UNIQUE, `BEGIN IMMEDIATE`;
duplicates recorded in `scheduler_triggers`), validates live-data freshness, runs the weekly graph to
`awaiting_approval` (or an explicit `insufficient_data`), and never approves or delivers. Restart
recovery uses a lease; failed slots retry up to a bound. With SQLite the trigger must share the
dashboard's volume (cron process in the same container); see [scheduling.md](scheduling.md).

## 20. Evaluation strategy [Implemented — Phase 9: docs/phase9-evaluation.md]

| Eval | Method |
|---|---|
| Feasibility | Every test question produces a draft, refusal, or fallback; traces recorded |
| Grounding | ≥ 15 labelled claims checked against source snapshots |
| Compliance | Adversarial advice/comparison/returns set → 100% refusal |
| Privacy | Canary suite across both loops → zero leaks |
| Edit correctness | DB before/after diff touches only the target rows |

All results come from recorded runs. Nothing is reported that was not run.
