# Weekly Review Feedback Loop (Phase 5)

| Field | Value |
|---|---|
| Status | **Implemented — offline deterministic path tested; Groq structured path fake-tested only (no live requests made)** |
| Last updated | 2026-12-07 |
| Code | `src/groww_capstone/feedback/` (`selection`, `themes`, `confusion`, `quotes`, `actions`, `pulse`, `explainer`, `reviewer`, `graph`, `service`, `previews`, `views`, `runtime`), `storage/weekly.py`, migration `0004_weekly_feedback.sql`, `jobs/weekly.py`, `app/pages/2_Weekly_Feedback.py` |
| Related | [canonical-explainers.md](canonical-explainers.md) · [weekly-evaluation.md](weekly-evaluation.md) |

One command runs every stage up to the human approval gate and stops. Nothing is approved,
appended to Google Docs, drafted in Gmail, or sent to MCP.

## 1. Graph

```mermaid
flowchart TD
    A[initialize] --> B[select_period] --> C[load_reviews] --> AQ[analyse_questions<br/>Phase 6] --> D{validate_sufficiency}
    D -- insufficient / stale / no data --> P[persist]
    D -- sufficient --> E[discover_themes] --> F[assign_reviews] --> G[rank_themes]
    G --> H[detect_confusion] --> I[select_quotes] --> J[propose_actions] --> K[compose_pulse]
    K --> L[retrieve_evidence] --> M[generate_explainer] --> V{validate}
    V -- pulse invalid, LLM actions, repair budget 1 --> R[repair_pulse] --> R2[repair_actions] --> K
    K -. after a repair .-> V
    V --> P --> Q[approval_gate] --> Z([END])
```

* **Typed state** (`WeeklyState`): IDs, codes, counts, and already-sanitized artefact text; every node
  update passes `guard_agent_state`. Review texts stay in the per-run workspace loaded from the
  sanitized store; they are never in traces or logs.
* **Bounded**: one pulse repair (`MAX_PULSE_REPAIRS = 1`); every LLM call goes through one shared,
  budgeted `StructuredLlmClient` per run (its single repair attempt is the only LLM retry — no
  nested loops); LangGraph recursion limit 46 as a backstop.
* **Terminal states**: `awaiting_approval` (a completed pulse and/or a completed explainer exists),
  `insufficient_data`, `blocked` (neither artefact could be produced honestly), `failed` (safe code).

## 2. Agents

| Agent | Nodes | Proposes | Deterministic gate |
|---|---|---|---|
| Theme Clustering Agent | `discover_themes`, `assign_reviews`, `rank_themes` | Lexicon clustering (offline) or Groq structured themes + one primary theme per review | Unknown/duplicate review IDs and unknown theme keys rejected; ≤ 5 themes; counts = persisted assignments; ≥ 2 reviews per theme; < 3 themes → `insufficient_themes` |
| Weekly Pulse Agent | `detect_confusion`, `select_quotes`, `propose_actions`, `compose_pulse` | Code-only quotes; template or Groq action proposals | Verbatim quote checks; actions linked to theme evidence, no numbers/quote marks/advice; fixed template; ≤ 250 words |
| Canonical Explainer Agent | `retrieve_evidence`, `generate_explainer` | Extractive bullets from official chunks | 2 verified, relevant, fresh official sources; claim-level evidence; see [canonical-explainers.md](canonical-explainers.md) |
| Independent reviewer | `validate` | — | `feedback/reviewer.py` re-derives counts, ranking, quotes, actions, labels, grounding, citations, privacy |

## 3. Review selection

* Historical mode needs an explicit ISO week; labels always start "Historical dataset … not current data".
* Live mode takes an explicit week or the **previous complete Asia/Kolkata week**, reads only
  `dataset_kind = 'live'` rows (never historical), refuses an unfinished week, and reports
  `no_data` / `stale_data` / `insufficient_reviews` as an `insufficient_data` terminal state.
* Weeks are IST ISO weeks (ingestion converts timestamps to IST dates first).
* Deduplication: exact duplicates are impossible (`text_sha256` UNIQUE at ingestion); within a week a
  letters-and-digits-only casefolded key removes near-duplicates (earliest kept). Reviews under 3
  words are excluded (`too_short`). Every exclusion is persisted with its code in `weekly_run_reviews`.
* The **dataset revision** (SHA-256 of the window's sorted review IDs and text hashes) is part of the
  run identity; the graph re-checks it and fails with `dataset_changed` if data moved mid-run.

## 4. Clustering algorithm (offline path)

Nine product areas, each a list of named regex signals (e.g. `customer_support`: support, customer
care, on hold, chat, ticket, no response…). A review's score per area is the number of distinct
signals matched × the area weight (payments 1.25, trust allegations 1.5, praise 0.5). The primary
theme is the highest score, ties broken by a fixed priority order (complaint areas before praise).
Reviews with no signal are **unclassified**. Ranking: review count ↓, then 1–2★ count ↓, then key.
Only themes with ≥ 2 reviews are themes, at most five; reviews of smaller or sixth-plus areas become
unclassified (counted in the pulse). Every assignment stores its matched signal names
(`theme_reviews.matched_terms`) — the explanation of the decision.

The lexicon was written while reading the 73 historical reviews; it is a **development artefact
tuned on this data**, not a held-out model. Labels are stable (one per area).

The optional Groq path sends opaque review IDs, ratings and sanitized text (wrapped as untrusted
data) and accepts a structured result only after `validate_llm_clustering`; counts are always
recomputed from the validated assignments. Provider failure, invalid output, or an exhausted budget
falls back to the lexicon path and the fallback is recorded in the trace and in the pulse notes.

## 5. Recurring confusion

Seven categories (MF expense ratio, exit load, KYC documents, trading charges unclear, withdrawal
availability, payment status, account verification). A review counts only when a topic term and a
confusion cue occur **in the same sentence**; ≥ 2 reviews make it recurring. Each record holds the
category, a code-owned description ("user-reported; not independently verified"), review IDs,
count, theme IDs, statement kinds (allegation / factual question / product feedback / user
experience), factual topic (or none), candidate official sources (verified, non-scheme sources whose
chunks carry that topic), and whether evidence is sufficient. The explainer topic is the
most-reported recurring confusion — **not** the easiest to answer.

## 6. Quotes

Exactly three, one per top theme then round-robin; each review quoted once. A quote is a whole
review or a run of whole sentences (abbreviations such as "e.g." do not end sentences),
6–24 words, from a quote-eligible (never redacted) primary member of the theme, and must contain no
placeholder, identifier, URL, or prompt-injection phrase. Re-verification: `text[start:end]` equals
the quote, the stored text still hashes to `text_sha256`, theme membership, and the ingestion
normaliser leaves the span unchanged. Ellipses are rendered **outside** the quotation marks.
**Limitation:** only sanitized, whitespace-normalised text is stored (no raw store by design), so
provenance is proven against the stored review, not the original Play Store bytes.

## 7. Actions

Exactly three proposals, one per top theme, labelled "proposals, not commitments". Each area has
code-owned variants ordered specific → generic with an evidence trigger; the first variant matched by
≥ 2 member reviews (or all members of a smaller theme) is used and those reviews become its
evidence. No numbers, impact estimates, quote marks, or investment language.

## 8. Pulse rendering and validation

Fixed Markdown template: title + week, historical/live label, eligible count, top three with counts,
theme/unclassified totals, recurring confusion, three quotes, three actions, the **recurring
investor questions** section, and data notes. Since Phase 6, the recurring-questions section shows
actual distinct-occurrence counts of groups with ≥ 5 occurrences, or "No recurring investor question
reached 5 occurrences this week", plus a synthetic-demonstration label when applicable; see
[bidirectional-integration.md](bidirectional-integration.md). Runs without a question analysis say
"Not available". Detail levels drop only theme labels after quotes and the notes; if it still exceeds 250
words the pulse is **incomplete** — quotes are never truncated. The reviewer checks word count,
sections, counts vs assignments, double counting, ranking, top three, quotes, actions, labels,
privacy, links, advice language and numbers outside quotes (only computed values allowed). The
`WeeklyPulse` Pydantic model is a second structural gate.

## 9. Persistence and lifecycle

`pending → running → awaiting_approval | insufficient_data | blocked | failed`. Run identity =
SHA-256(pipeline version, mode, week, dataset revision, analysis revision; since Phase 6 also the
question-dataset revision, the grouping version, and the synthetic-demonstration flag). A changed
eligible question set is a new analysis revision with `rerun_of`; repeating a run returns
the stored result; `--rerun` creates analysis revision + 1 with `rerun_of`; terminal runs, pulse
revisions and explainer revisions are immutable (DB triggers). A `running` run is refused unless its
start is older than 30 minutes (restart recovery reclaims it under the same ID). All artefacts are
written in one transaction with the terminal status. A completed pulse and a blocked explainer are
stored independently (`weekly_explainer_outcomes`).

## 10. Privacy boundaries

CSV → `guard_review_text` (redact; redacted reviews never quote-eligible) → storage re-scan →
graph state guard on every node → `guard_llm_request` before any model call → model output privacy
scan → storage re-scan of every artefact → allowlisted logs only. Review text is untrusted: an
instruction-like review is analysed as data, flagged in the trace, and never quoted.

## 11. Approval preparation (Phase 7)

`feedback/previews.py` renders the Docs-append and Gmail-draft previews (separate content hashes) and
the explainer publication preview, and builds the content-approval binding (target, exact revision,
SHA-256). Nothing writes approval records or calls external services.

## 12. Phase 6 integration (implemented)

* A new `analyse_questions` node (after `load_reviews`) groups the week's eligible investor-question
  occurrences, as described in [question-frequency-analysis.md](question-frequency-analysis.md).
  The pulse section, the structured `recurring_investor_questions` record (group IDs, counts, opaque
  occurrence IDs, data label) and the independent reviewer (`review_question_analysis` re-reads the
  occurrence rows) all use it. The analysis is persisted in the same transaction as the run.
* The Canonical Explainer Agent considers the review confusion and triggered question groups
  (origin `review_confusion` / `recurring_questions` / `both`). Every attempted topic is stored in
  `weekly_explainer_topics`; the top topic stays the primary outcome.
* Investor-loop reuse of approved explainers: [bidirectional-integration.md](bidirectional-integration.md).
* Approval of explainers is Phase 7; until then every produced explainer stays `in_review`.

## 13. Commands

```powershell
.\.venv\Scripts\python -m groww_capstone.jobs.weekly import --csv <path> --dataset historical
.\.venv\Scripts\python -m groww_capstone.jobs.weekly run --mode historical --week 2026-W35
.\.venv\Scripts\python -m groww_capstone.jobs.weekly run --mode live --previous-week --trigger scheduler
.\.venv\Scripts\python -m groww_capstone.jobs.weekly list | show-pulse | themes | trace-reviews | explainer | findings | trace --run-id <id>
.\.venv\Scripts\python -m groww_capstone.jobs.weekly explainers [--status in_review] [--topic general.kyc]
.\.venv\Scripts\python -m groww_capstone.jobs.weekly preview --run-id <id> --kind docs|gmail|explainer
.\.venv\Scripts\python -m groww_capstone.jobs.weekly smoke
.\.venv\Scripts\python eval\run_weekly_eval.py
```

`run` exits 0 for any honest terminal state and 4 for `failed`, so an external scheduler (Phase 9: `jobs.scheduler tick`, see scheduling.md)
can call it unattended. No scheduler is configured.
