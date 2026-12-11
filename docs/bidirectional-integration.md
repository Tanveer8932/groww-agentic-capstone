# Bidirectional Loop Integration (Phase 6)

| Field | Value |
|---|---|
| Status | **Both directions implemented and demonstrated** in isolated tests and an isolated evaluation database. Production reuse needs a real approval (Phase 7) |
| Last updated | 2026-12-07 |
| Schema | v5 (`0005_bidirectional.sql`, additive) |
| Related | [question-frequency-analysis.md](question-frequency-analysis.md) · [canonical-explainers.md](canonical-explainers.md) · [integration-evaluation.md](integration-evaluation.md) |

## Direction A: investor questions → weekly pulse

```mermaid
flowchart LR
    Q[Investor question] --> G[guard_investor_question<br/>reject identifiers]
    G -->|accepted| QQ[(investor_questions<br/>occurrence_id, IST week,<br/>origin, scope, route)]
    QQ --> P[Three-agent investor graph<br/>frequency_eligible at completion]
    P --> QQ
    QQ -->|eligible, factual, in week| A[analyse_questions node<br/>partition + synonyms + qualifiers<br/>+ BGE complete linkage]
    A --> T{count >= 5?}
    T -->|yes| PL[Pulse: Recurring investor questions<br/>label: actual count]
    T -->|no| PN[Pulse: none reached 5]
    A --> RV[Weekly reviewer re-reads<br/>occurrence rows]
    RV --> PL
    A --> CX[Canonical Explainer Agent<br/>question group = confusion evidence]
    A --> DB[(question_frequency_analyses<br/>question_group_results)]
```

* The weekly graph has a new node, `analyse_questions`, between `load_reviews` and
  `validate_sufficiency`. The `insufficient_data` path persists the analysis too.
* The pulse section reads `## Recurring investor questions (5 or more this week)`, followed by up to
  three lines of the form `- <code-owned label>: <count> questions` (one line at the compact detail
  level, plus "N more in the run details"). If nothing triggered, it says
  `No recurring investor question reached 5 occurrences this week.` In demonstration mode it adds
  `Synthetic demonstration questions, not investor activity.` The mandatory sections, quotes and
  actions are unchanged; the 250-word cap still applies to the whole body.
* **Independent validation** (`feedback/reviewer.py`):
  * Rendered section: the heading exists; the top group's line and count match; every rendered
    count is a computed count; nothing below 5 appears; the synthetic label is present iff
    demonstration mode is on.
  * Records (`review_question_analysis`): every occurrence ID exists, is in the selected week, is
    eligible and in scope, is synthetic only in demonstration mode, and is counted once; each count
    equals its distinct IDs; trigger = count ≥ 5; the partition matches the stored metadata; the
    eligible set has not changed (fingerprint).
  * Any failure makes the pulse non-approvable.
* **Run identity** (`feedback/service.py`): the run key adds the question-dataset revision (a
  fingerprint of the eligible occurrence set), the grouping version, and the synthetic flag.
  * Identical review and question datasets return the stored run.
  * A changed question set creates a new run with `analysis_revision + 1` and `rerun_of` pointing at
    the previous run.
  * Earlier runs are immutable history.
  * The new identity columns are immutable (trigger). The analysis link is written once, in the
    same transaction as every other artefact.

## Direction B: approved canonical knowledge → investor reply

```mermaid
flowchart TD
    Q[Sanitized question] --> O[Orchestrator: topic, facet,<br/>scheme, plan]
    O --> PR[plan_retrieval]
    PR --> CL{canonical_lookup<br/>SqliteCanonicalReuse}
    CL -->|explainer for topic key?| S{approved status AND<br/>content approval bound to<br/>exact revision + SHA-256?}
    S -->|no| REJ[reuse rejected:<br/>safe reason code]
    S -->|yes| H{re-rendered content<br/>hash matches?}
    H -->|no| REJ
    H -->|yes| SRC{2 sources registered, same URL,<br/>verified, current revision, fresh?}
    SRC -->|no| REJ
    SRC -->|yes| CLM{claim evidence present and<br/>verbatim in current chunks?}
    CLM -->|no| REJ
    CLM -->|yes| APP{topic, scheme, plan match;<br/>facet and qualifiers covered<br/>by ONE source?}
    APP -->|no| REJ
    APP -->|yes| C[Candidate: ≤ 3 verbatim sentences,<br/>1 original official URL,<br/>current last-checked footer]
    C --> R[Independent compliance reviewer]
    REJ --> F[select_sources → hybrid retrieval<br/>normal retry budget]
    F --> R
    R -->|pass| AW[awaiting_human_review]
    R -->|fail on a canonical draft| RG[regenerate with fresh<br/>retrieval only]
    RG --> F
```

* **Where**: `rag/graph.py::canonical_lookup`, which runs before `select_sources`/`retrieve`. When
  reuse is accepted the subgraph ends there, so the hybrid retriever is **never called**
  (`retrieval_attempts = 0`). Tests and the demonstration count retriever calls with a spy.
* **Trace codes**: `canonical_lookup_attempted`, `canonical_match_found`,
  `canonical_reuse_accepted` / `canonical_reuse_rejected` + reason, `fresh_retrieval_skipped` /
  `fresh_retrieval_required`, `regeneration_fresh_retrieval`. The reviewer's verdict is recorded per
  round.
* **Persistence**: `canonical_reuse_log` (append-only) holds one row per lookup with the decision,
  reason, explainer ID and revision, cited source and revision, fresh retrieval count, and the
  reviewer's verdict on the canonical candidate. The draft revision's `generation` is
  `canonical_reuse`. The routing note (internal, never customer text) carries
  `factual_draft:canonical_reuse:<explainer>:r<revision>`.
* **Reply format**: exactly one visible citation. It is the explainer's **original** official URL,
  never the internal explainer record. All sentences come from that one source (a candidate whose
  claims span two sources is impossible: `FactualDraftCandidate` rejects it). The answer is at most
  three sentences. A facet-specific question gets only facet sentences. The footer shows the
  source's current last-checked date (the reviewer requires it). The explainer's stored date stays
  in the reuse record.
* **Canonical approval ≠ reply approval**: the reused candidate goes through the same
  deterministic compliance reviewer as any draft. If the reviewer rejects it, the graph regenerates
  **with fresh retrieval only** (`allow_canonical=False`), within the unchanged global retrieval
  budget. Every reply still ends `awaiting_human_review`.

### Approval boundary (Phase 6 vs Phase 7)

| | Phase 6 |
|---|---|
| Production explainers | Always created `in_review` (pending). No auto-approval, no direct status update, no weakened constraint. |
| Proof of approval | Not the status string alone. Reuse requires an `approved` **content approval** in `approval_records` for `canonical_explainer` / that ID / that revision, with approver and decision time, whose SHA-256 equals the stored hash. The re-rendered content must also still hash to it. |
| Isolated fixtures | Tests and the demonstration insert such a record with approver `isolated-fixture:…` inside temporary or evaluation databases only. Production (`investor/runtime.py`) constructs the validator with `allow_fixture_approvals=False`, so a fixture is refused (`fixture_approval_not_allowed`). |
| Production state today | 0 explainers and 0 approval records in the runtime DB. Any lookup is `no_candidate` or `explainer_pending`; reuse cannot happen until Phase 7 records a real approval. |

## Explainer origin

The Canonical Explainer Agent now considers, in priority order:

1. the most-reported recurring **review** confusion. A triggered general question group on the same
   factual topic is merged into it, giving origin `both`;
2. triggered **question** groups, in rank order (origin `recurring_questions`). A scheme-specific
   group is blocked with `scheme_specific_two_source_explainer_unavailable`, because the corpus has
   one official page per scheme and plan, not two.

Candidates are tried in order until one produces a draft, up to three. Every attempt is stored in
`weekly_explainer_topics`. The highest-priority topic remains the run's primary outcome
(`weekly_explainer_outcomes`, `weekly_runs.explainer_outcome`), so a blocked top topic is **never
silently replaced**. A recurring question is evidence of confusion, never of a fact: bullets still
come only from registered, verified official sources with claim evidence.

## Commands

```powershell
.\.venv\Scripts\python -m groww_capstone.jobs.questions analyse --week 2026-W38 --include-synthetic
.\.venv\Scripts\python -m groww_capstone.jobs.weekly run --mode historical --week 2026-W38 [--include-synthetic-questions]
.\.venv\Scripts\python -m groww_capstone.jobs.weekly questions --run-id wrun_...
.\.venv\Scripts\python -m groww_capstone.jobs.weekly explainer-topics --run-id wrun_...
.\.venv\Scripts\python -m groww_capstone.jobs.canonical library
.\.venv\Scripts\python -m groww_capstone.jobs.canonical eligibility --question "What documents are required for KYC?"
.\.venv\Scripts\python -m groww_capstone.jobs.canonical traces --question-id qst_...
.\.venv\Scripts\python -m groww_capstone.jobs.bidirectional_demo --week 2026-W38 --out eval\results\<new file>.json
```

The demonstration needs no credentials. It writes a **new** evaluation DB under
`<runtime>\eval\` and reads the runtime DB read-only. See
[integration-evaluation.md](integration-evaluation.md).

## Phase 7: production approval path

Canonical explainers are now published only through the authenticated approval service
(`docs/human-approval.md`): an operator previews the exact revision, approves it with the echoed
revision + SHA-256, and the explainer becomes `approved` in the same transaction (a previously
approved explainer of the same topic is superseded). Production reuse additionally requires
`decided_via = approval_service:v1` and refuses `test-operator:` / `isolated-fixture:` approvers;
edited, rejected, withdrawn, superseded or stale explainers are not reusable. Verified offline in
`test_phase7_approval_service.py` and the Phase 7 demonstration (0 fresh retrievals, 1 official
citation, reviewer pass, reply awaiting its own approval). The runtime DB still has no explainer
approval: no operator account is configured.
