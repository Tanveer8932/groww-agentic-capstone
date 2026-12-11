# Question-Frequency Analysis (Phase 6, direction A)

| Field | Value |
|---|---|
| Status | **Implemented and tested offline**; real BGE used for calibration, the demonstration, and one optional unit test |
| Last updated | 2026-12-07 |
| Code | `feedback/question_frequency.py`, `storage/question_frequency.py`, migration `0005_bidirectional.sql`, `jobs/questions.py` |
| Grouping version | `qfreq-1` · method `partition+bge_complete_linkage` |
| Tests | `tests/unit/test_phase6_question_frequency.py` (21), `tests/integration/test_phase6_bidirectional.py` (13) |

## 1. Input: eligible occurrences

`SqliteQuestionFrequencyRepository.occurrences(week, include_synthetic)` reads only
`investor_questions` rows with:

* `iso_week` = the selected **Asia/Kolkata** ISO week (computed at intake, immutable);
* `frequency_eligible = 1`. Phase 4 sets this only for completed questions (`awaiting_human_review`)
  that are not prompt injection or account-specific;
* the Phase 6 scope filter: the orchestrator `scope_category` ∈ {`factual_scheme`,
  `factual_general`, `ambiguous_scheme`, `ambiguous_plan`} and `route` ∉ {`unsupported`, `refuse`}.
  This excludes advice, recommendation, comparison, performance, returns, account-specific, prompt
  injection, out-of-scope and unsupported-topic (tax, nomination, account servicing) questions.
  Rows completed before Phase 6 have no scope recorded; they qualify only with factual intent and a
  topic;
* `origin <> 'synthetic_fixture'` unless the caller explicitly asks for the labelled
  **demonstration mode**.

What never creates an occurrence (Phase 4 guarantees, re-tested in Phase 6):

* privacy-rejected input (never stored);
* a duplicate submission with the same idempotency key or session token (returns the existing
  question);
* a queue retry (a new `question_processing_runs` row, not a new question);
* a weekly graph regeneration (it reads occurrences and never writes questions).

Questions that carried an identifier are stored redacted and routed as account-specific, so they
are not counted either. This was observed in the privacy canary test.

## 2. Grouping algorithm

1. **Exact partition**: `(topic, facet, scheme_id | general, plan | unspecified)`, all taken from
   the orchestrator. Different schemes, plans, topics or facets never share a group. Examples:
   exit load vs expense ratio, minimum SIP vs minimum lump sum, a general definition vs a
   scheme-specific value, Direct vs Regular.
2. **Lexical normalisation**: registered scheme names and aliases, `HDFC`, and plan words are
   masked; financial synonyms are canonicalised. Examples: redemption, withdrawal, or early-exit
   charge/fee → `exit load`; "fee applies when redeeming" → `exit load`; TER, total expense ratio,
   fund management fee → `expense ratio`; proofs or papers → `documents`; smallest SIP instalment →
   `minimum sip`; one-time investment → `minimum lump sum`; know your customer → `kyc`. The text is
   then casefolded and reduced to letters and digits. Identical normalised text is an exact match
   (similarity 1.0).
3. **Answer-changing qualifiers**: two questions whose qualifier sets differ never group, at any
   similarity. The qualifiers are switch, per-instalment, NRI or overseas, minor, joint, corporate
   or HUF/trust entity, tax or GST, timing (cut-off, declared, how long, interrogative "when is…"),
   modification, calculation, portability ("same KYC across…"), status or verification, and
   mandatory.
4. **Semantic check**: within a partition the masked, canonicalised, *sanitized* texts are embedded
   with the existing FastEmbed `BAAI/bge-small-en-v1.5` model as passages. Grouping uses
   complete-linkage: an occurrence joins a group only if its cosine similarity to **every** member
   is ≥ τ = **0.85**, or ≥ **0.90** in the topic-less `general` partition. Ambiguous chains (A~B,
   B~C, A≁C) therefore split. That is deliberately conservative.
5. **Order and IDs**: occurrences are processed in `(received_at, occurrence_id)` order. The group
   ID is `stable_id("qgr", week, partition, earliest occurrence ID)`. It is opaque, never derived
   from text or personal identifiers, and stays the same when a sixth occurrence joins.
6. **Counting and trigger**: the count is the number of distinct opaque occurrence IDs. A group is
   triggered when count ≥ **5** (`FREQUENCY_THRESHOLD`). Ranking: count ↓, then the earliest
   occurrence, then the group ID.

Embeddings are computed per analysis and **never persisted**. There is no new vector database.

## 3. Threshold calibration

The development set is `eval/datasets/question_pairs_v1.yaml`: 15 positive and 13 negative
synthetic pairs, including the brief's examples. The holdout set is
`question_pairs_holdout_v1.yaml`: 6 positive and 8 negative pairs, written **before** calibration
and never used for tuning.

| Step | Result |
|---|---|
| Raw BGE on masked text (no synonyms, no qualifiers) | **Not separable**: same-partition positives 0.6875–0.9725; same-partition negatives 0.6607–0.8767 (the switching question) |
| + financial synonym canonicalisation | Same-partition positives 0.8645–1.0 |
| + answer-changing qualifier rule | Every same-partition negative differs in a qualifier; no qualifier-equal negative remains in the dev set |
| Chosen τ | **0.85**: below the lowest positive (0.8645) and above every observed qualifier-equal raw negative (max 0.7544) |

| Set | Pairs | Correctly grouped positives | Incorrect splits | Correctly separated negatives | Incorrect merges | File |
|---|---|---|---|---|---|---|
| Dev, first run (τ 0.85) | 28 | 12/15 | 3 | 13/13 | 0 | `eval/results/phase6_grouping_dev_v1.json` |
| Dev, post-fix* | 28 | **15/15** | 0 | **13/13** | **0** | `phase6_grouping_dev_v1_postfix.json` |
| **Holdout, official first run** | 14 | **4/6** | 2 | **8/8** | **0** | `phase6_grouping_holdout_v1.json` |
| Holdout, post-fix re-run | 14 | 4/6 | 2 | 8/8 | 0 | `phase6_grouping_holdout_v1_postfix.json` (identical) |

\* Dev fix: the timing qualifier matched the bare word "when" inside "fee applies *when*
redeeming". It now matches only interrogative "when is/are/does…". The dev metrics are tuned
numbers.

The two holdout splits are conservative errors, not merges:

* h03: "minimum **one-time investment amount**" was classified by the Phase 4 orchestrator as
  `scheme_category`, so it fell into a different partition. This is a topic-classifier recall gap.
* h05: "How long are units … locked in" carries the timing qualifier "how long", but the lock-in
  question it was paired with does not.

## 4. Persistence and traceability

`question_frequency_analyses` stores one row per analysis. The analysis ID is deterministic:
week | synthetic flag | grouping version | occurrence fingerprint. The row also holds the
eligible count, group and trigger counts, threshold, embedder, and τ.
`question_group_results` stores one row per group: representative question, code-owned label,
normalised intent, topic, facet, scheme, plan, distinct count, opaque occurrence IDs, synthetic
count, method and version, confidence (similarities, qualifiers, partition), and triggered flag.
A CHECK enforces `triggered = (count >= 5)`. Both tables are append-only (triggers).

The representative question is the medoid member text, used only if it was never redacted, has no
injection phrase, and passes a fresh identifier scan. Otherwise it is the code-owned label, for
example "Exit load (HDFC Mid Cap Fund, Direct Plan)". The pulse always renders the code-owned
label.

Trace path: pulse line → `weekly_runs.question_analysis_id` → `question_group_results.occurrence_ids_json`
→ `investor_questions.occurrence_id` (sanitized text, week, origin, eligibility) →
`question_processing_runs` (attempts) → reply draft.

## 5. Commands

```powershell
.\.venv\Scripts\python -m groww_capstone.jobs.questions analyse --week 2026-W50 [--include-synthetic] [--store]
.\.venv\Scripts\python -m groww_capstone.jobs.questions groups --week 2026-W50 [--triggered]
.\.venv\Scripts\python -m groww_capstone.jobs.questions show --analysis-id qfa_...
.\.venv\Scripts\python eval\run_question_grouping_eval.py --dataset eval\datasets\question_pairs_v1.yaml --calibrate --out <new file>
```

## 6. Limitations

* Grouping quality depends on the Phase 4 orchestrator's topic, facet, scheme and plan
  classification. A misclassified paraphrase lands in another partition and is under-counted
  (holdout h03).
* The synonym and qualifier lexicons are developer-written and checked on 28 dev and 14 holdout
  synthetic pairs. That is a small sample, not a measured production recall.
* No genuine investor questions exist yet: the runtime database has 0 questions. Every count shown
  so far is synthetic and labelled as such.
