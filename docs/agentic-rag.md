# Agentic RAG — design and behaviour (Phase 3)

| Field | Value |
|---|---|
| Last updated | 2026-12-06 |
| Code | `src/groww_capstone/rag/` (graph, scope, planner, grading, drafting, grounding, canonical, messages, models) |
| Entry point | `run_agentic_rag(SanitizedText, RagContext) -> RagRun` (composable into the Phase 4 investor graph) |
| LLM | Optional. Default path is fully deterministic. **No live model call was made in Phase 3.** |

## 1. Retrieval architecture

```
official pages ─▶ fetcher (allowlist, SSRF, robots, limits) ─▶ extractor (untrusted HTML → blocks)
   ─▶ snapshot (sanitized, SHA-256, revision) ─▶ chunker (section-aware, provenance offsets)
   ─▶ FastEmbed BAAI/bge-small-en-v1.5 (384-d, L2-normalised) + BM25 ─▶ NumPy index + manifest
query ─▶ exact metadata filter (source IDs, scheme, plan, topic) ─▶ dense ∪ BM25 candidate pool
   ─▶ fusion (weighted: w·dense + (1−w)·BM25/max, default w=0.5; or RRF) ─▶ top-k hits + features
```

Filters run **before** scoring: a chunk outside the plan's sources/scheme/plan can never be returned.
No vector database is used.

## 2. Decision graph

```mermaid
stateDiagram-v2
    [*] --> intake
    intake --> scope_check
    scope_check --> [*]: refuse (advice, recommendation, comparison, performance, returns, account, injection, unsupported)
    scope_check --> [*]: clarify (scheme or plan ambiguous)
    scope_check --> plan_retrieval: answer
    plan_retrieval --> [*]: unsupported plan (e.g. Regular Plan not registered) / no verified source
    plan_retrieval --> canonical_lookup
    canonical_lookup --> [*]: approved explainer (Phase 6 reuse)
    canonical_lookup --> select_sources: no match (always, in Phase 3)
    select_sources --> retrieve
    retrieve --> grade
    grade --> draft: sufficient
    grade --> refine: insufficient, retry budget left, new strategy available
    grade --> fallback: contradictory / terminal (unit not stated) / budget exhausted
    refine --> retrieve: revised plan + new query
    refine --> fallback: no new strategy
    draft --> validate
    validate --> finalize: grounded
    validate --> fallback: validation failed
    finalize --> [*]
    fallback --> [*]
```

Stages map to the required 13: sanitized question (intake) → scope → structured plan → canonical
lookup → source selection → focused query → hybrid retrieval → evidence grading → decision → query
refinement → grounded draft → citation validation → structured result.

## 3. Scope routing (deterministic, before any retrieval)

`rag/scope.py` classifies with ordered rules: prompt injection → account-specific / personal data
(including redaction placeholders such as `[PAN]`) → return calculation → return prediction →
comparison → performance → recommendation → suitability → unregistered scheme → out of scope →
ambiguity (no scheme for a value question, several schemes, plan missing for plan-specific topics) →
factual. Refusals use fixed messages (`rag/messages.py`); an educational link is attached only from a
**verified** source in the current index. The LLM is never asked whether a question is in scope.

## 4. Retrieval plan

`RetrievalPlan` holds: intent, topic, scheme, plan, required source categories, candidate source IDs,
search queries, evidence requirements, clarification flags, strategy, and planner kind. The
deterministic planner always runs; an optional LLM may only **propose** extra phrasings, validated
against the registry (no URLs; source IDs must be a subset of the deterministic candidates; any
violation reverts to the deterministic plan, trace code `llm_plan_rejected`). `validate_plan` rejects
unregistered, unverified, wrong-scheme, and wrong-plan candidates.

## 5. Evidence grading rules (`rag/grading.py`)

A hit is usable only if every applicable check passes; failures are recorded as codes:

| Check | Code on failure |
|---|---|
| dense similarity ≥ `RETRIEVAL_MIN_SCORE` (0.5) | `low_relevance` |
| unrecognised topic: ≥ 60% of the question's content terms appear in the chunk | `low_lexical_coverage` |
| chunk scheme = requested scheme (any similarity) | `wrong_scheme` |
| chunk source is a planned candidate | `source_not_planned` |
| plan-specific topic: requested plan **and** plan stated by the page (content, structured data, or title) | `wrong_plan`, `plan_label_missing` |
| chunk tagged with the requested topic | `topic_mismatch` |
| value topics: non-illustrative value **with a unit** | `value_unit_unstated`, `illustrative_only`, `no_numeric_value` |
| exit load: conditions present | `conditions_missing` |
| source verified and checked within 30 days | `source_unverified`, `source_stale` |
| chunk URL equals the registered URL | `citation_unavailable` |

Evidence is then restricted to the best **single source** (exactly one citation). For one scheme's
value topics, differing values for the same unit across passing chunks are **contradictory** and block
an answer.

## 6. Retry policy

* Budget: `MAX_RETRIEVAL_RETRIES` (default 2, hard max 3) → at most 3 retrievals.
* A retry needs a concrete reason and a **new** query; strategies in priority order:
  `conditions` (exit-load conditions missing) → `plan_labelled` → `section_targeted` (wrong section /
  weak match; adds a topic filter) → `topic_expansion` → `widen_sources` (general questions only; may
  add scheme-page definitions, never non-registered sources).
* A strategy is never repeated and a query already tried is never re-run.
* Terminal reasons skip retries: `value_unit_not_stated`, contradictions.
* Retrieval retries are distinct from transient **network** retries (`SOURCE_FETCH_MAX_ATTEMPTS`) and
  from LLM **repair** retries (`LLM_MAX_REPAIR_RETRIES`).
* LangGraph `recursion_limit` (21 for 2 retries; `rag.graph.recursion_limit`) is a hard backstop.

## 7. Drafting and citation validation

* Default drafter is **extractive**: verbatim evidence sentences (illustrative examples skipped;
  "…as follows:" joined with its formula; complementary exit-load exception kept) plus attribution
  scaffolding ("For HDFC Mid Cap Fund (Direct Plan): …").
* `FactualDraftCandidate`: body ≤ 3 sentences without links; exactly one citation (source, revision,
  URL, chunk); footer `Last updated from sources: <date the page was last checked, IST>`; optional
  `effective_date` only if the cited text states one; claim-level evidence (chunk + offsets); internal
  routing note kept out of `customer_text`.
* `validate_factual_draft` rejects: invented/unregistered links, citation count ≠ 1, revision
  mismatch, wrong-scheme or wrong-plan citations, > 3 sentences, footer date mismatch, advice
  language, sentences not covered by the cited chunk, numbers absent from the evidence or with a
  different unit, bare numbers the source shows without a unit, omitted conditions or exceptions.
* A failed draft becomes an insufficient-evidence result; nothing is "fixed up" with general knowledge.

## 8. Result types

`factual` · `refusal` · `clarification` · `insufficient_evidence` · `canonical_match`. The fallback
names only the documents **actually searched**, states the limitation, and adds a verified educational
link when one exists. None of these is an approved or delivered reply (Phase 4 reviewer + Phase 7
approval follow).

## 9. Privacy integration

* The graph accepts only `SanitizedText` (from `guard_investor_question`).
* Every node update passes `guard_agent_state`; numeric state leaves are scanned without
  short-message heuristics (offsets are not codes).
* LLM requests pass `guard_llm_request`; LLM outputs are privacy-scanned and schema/semantically
  validated before use; rejected outputs are never echoed back in repair prompts.
* Trace events hold stage, decision, codes, source/chunk IDs, scores, and retry counts only — no
  question text, prompts, model output, evidence text, or reasoning.
* No checkpointer is configured in Phase 3.

## 10. LLM provider foundation

`llm/client.py` (`StructuredLlmClient`): request guard, per-run request budget, timeout, bounded repair,
normalised errors, output privacy scan; no caching or tracing of prompts/responses. `llm/groq_provider.py`
imports the SDK lazily and is never constructed without `GROQ_API_KEY`; `client_from_settings` returns
`None` unless `RAG_USE_LLM=true` **and** a key is set. `llm/fake.py` is the deterministic test double.
**Real-model validation is pending** (no key configured; live calls were out of scope for Phase 3).

## 11. Commands

```powershell
.\.venv\Scripts\python -m groww_capstone.jobs.index build
.\.venv\Scripts\python -m groww_capstone.jobs.index verify
.\.venv\Scripts\python -m groww_capstone.jobs.index diagnose --query "exit load" --scheme hdfc-mid-cap
.\.venv\Scripts\python -m groww_capstone.jobs.rag_smoke --builtin
.\.venv\Scripts\python -m groww_capstone.jobs.rag_smoke --question "What is the lock-in of HDFC ELSS Tax Saver Fund?"
.\.venv\Scripts\python eval\run_retrieval_eval.py
```

## 12. Known limitations

* Topic recognition is keyword-based: a scheme question whose subject is not recognised (held-out
  examples: "smallest SIP instalment", "capital gains tax on ELSS redemption") can receive a
  **grounded and cited but non-responsive** answer. Planned fix: a responsiveness check in the Phase 4
  independent reviewer (and/or lexical coverage for all topics).
* Dense similarity does not separate relevant from off-corpus questions (measured overlap), so
  relevance relies on topic, scheme, and lexical checks rather than a score threshold.
* The extractive drafter can include an adjacent rule sentence (e.g. bonus-unit exit-load note);
  it is from the same cited source and passes grounding, but is not always necessary.
* Only Direct Plan pages exist; scheme TER values have no stated unit; NAVs are client-rendered.

## 13. Phase 4 changes (composition into the investor graph)

* `run_agentic_rag(question, ctx, options=RagRunOptions(...))` — the investor graph passes the
  remaining global retry budget, a topic override and excluded chunk IDs for a reviewer-driven
  regeneration, and `deterministic_only`. Without options, behaviour is unchanged (dev set 43/43).
* `RagRun` also returns the graded evidence chunk IDs and the searched source IDs, which the
  independent reviewer re-checks.
* Question topics now use `rag/topics.py` (source-text patterns + investor paraphrases such as
  "smallest SIP instalment", "redemption charge", "fund management expenses"); source/chunk tagging is
  unchanged.
* Topics no registered source covers (tax, nomination, account servicing) stop before retrieval with
  a precise fallback (`unsupported_tax`, …) instead of a nearby fact.
* Scope router additions: performance phrasings ("what returns did … give"), suitability for a kind
  of person ("right for a beginner like me"), and definitional "how is the X of a scheme calculated".
* The RAG result is an unapproved candidate; see investor-response-loop.md and compliance-reviewer.md.

