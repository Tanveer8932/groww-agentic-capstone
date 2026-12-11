# Integration Evaluation (Phase 6)

| Field | Value |
|---|---|
| Date | 2026-12-07 |
| Labels | Offline and deterministic (no LLM, no network); **synthetic** investor questions; real **historical** W38 reviews (not current); real registered, verified official corpus and BGE index; **isolated** approval fixture (not a human approval) |
| Result files | `eval/results/phase6_bidirectional_demo_v1.json`, `phase6_grouping_dev_v1.json`, `phase6_grouping_dev_v1_postfix.json`, `phase6_grouping_holdout_v1.json`, `phase6_grouping_holdout_v1_postfix.json`, `phase6_investor_regression_v1.json` (none overwritten; earlier phases' files untouched) |
| Not this phase | The final assembled-system evaluation (≥ 15 traceable claims) is Phase 9 |

## 1. Development vs unseen

| Item set | Kind | Notes |
|---|---|---|
| `question_pairs_v1.yaml` (28 pairs) | **Development**, tuned on | τ and the qualifier and synonym rules were chosen against it |
| `question_pairs_holdout_v1.yaml` (14 pairs) | **Holdout**, written before calibration | Official first run recorded; the post-fix re-run is identical |
| Demonstration questions | Development / known | The brief's examples. They are reused in tests, so not unseen |
| Investor regression (32 fresh + 16 holdout) | Known items | Regression check after the `rag/topics.py` exit-load paraphrase change |

## 2. Grouping

| Metric | Dev (post-fix, tuned) | Holdout (first run, official) |
|---|---|---|
| Positive pairs grouped | 15/15 | 4/6 |
| Incorrect splits | 0 | 2 (h03 topic misclassified as `scheme_category`; h05 "how long" timing qualifier) |
| Negative pairs kept apart | 13/13 | 8/8 |
| **Incorrect merges** | **0** | **0** |
| Dev first run (before the "when" qualifier fix) | 12/15, 3 splits, 0 merges | — |

Calibration details are in [question-frequency-analysis.md](question-frequency-analysis.md) §3.

## 3. Isolated bidirectional demonstration (`jobs.bidirectional_demo`, week 2026-W38)

The evaluation database `phase6_demo_20261207T164615Z.db` (under `<runtime>\eval\`) was populated
by a read-only copy of 73 reviews, 2 imports, 16 sources and 30 source revisions from the runtime
DB. Two earlier invocations aborted on demonstration-script errors before writing results (a
source-verification trigger during the copy; a WAL lock in the Scenario E copy step). Each created
its own new evaluation DB, wrote no result file, and never touched the runtime DB. The run below is
the first completed run.

### Scenario A: threshold crossing (the brief's exit-load paraphrases, HDFC Mid Cap Direct)

| Step | Distinct occurrences | Weekly analysis revision | Pulse line | Pulse words |
|---|---|---|---|---|
| 4 questions | 4 | 1 | "No recurring investor question reached 5 occurrences this week." | 233 |
| + 5th independent question | **5** | 2 (`rerun_of` rev 1) | `Exit load (HDFC Mid Cap Fund, Direct Plan): 5 questions` | 234 |
| + 6th (with idempotency key) | **6** | 3 | `…: 6 questions` | 234 |
| Reprocess the 6th | 6 | — | queue returns `skipped` (not pending) | — |
| Resubmit with the same idempotency key | 6 | — | `created = false`, same question | — |
| Identical datasets re-run | 6 | 3 (**reused**, idempotent) | — | — |

Every step had 0 weekly reviewer findings. The queue retry case is tested in
`test_processing_retry_does_not_increase_counts`: two processing attempts, one occurrence.

### Scenario B: negative grouping

Eight unrelated or ineligible questions were added: Small Cap; Regular plan; expense ratio; minimum
SIP; minimum lump sum; general exit-load definition; "Should I invest…" (refused, not eligible);
and switching (qualifier). The **target group stayed at 6**. Each eligible one formed its own
partition or group with count 1, and the advice question was excluded. In real-analytics mode
(synthetic excluded) there were **0** eligible occurrences.

### Scenario C: canonical explainer generation (after 5 KYC-document paraphrases)

The analysis-revision-4 pulse, quoted verbatim (historical reviews; synthetic questions):

```
## Recurring investor questions (5 or more this week)
- Exit load (HDFC Mid Cap Fund, Direct Plan): 6 questions
- KYC documents (general): 5 questions
Synthetic demonstration questions, not investor activity.
```

The pulse is **239 words** with 3 verified quotes and 3 actions; the top themes and quotes are
unchanged. Explainer topics attempted, in priority order:

| # | Topic | Origin | Outcome |
|---|---|---|---|
| 1 | `general.trading_charges_unclear` | review_confusion | **blocked**: `no_registered_source_for_trading_charges`. This is the run's primary outcome; not replaced |
| 2 | `hdfc-mid-cap.exit_load` | recurring_questions | **blocked**: `scheme_specific_two_source_explainer_unavailable` |
| 3 | `general.kyc` | recurring_questions | **completed**: 4 bullets, **2** official citations (`sebi-kyc` investor.sebi.gov.in/kyc.html r1, `amfi-kyc` amfiindia.com/kyc r1, last checked 2026-12-06), 4 claim-evidence rows, status `in_review`, `approved_at` NULL |

### Scenario D: approved canonical reuse

| Check | Before approval | After the isolated approval fixture |
|---|---|---|
| Reuse decision | rejected, `explainer_pending` | **accepted**, `approved_current_applicable` |
| Generation | `rag_agent` | `canonical_reuse` |
| Fresh hybrid retrieval calls (spy) | 1 | **0** (recorded `retrieval_attempts` 0) |
| Visible official citations | 1 | **1**: `https://investor.sebi.gov.in/kyc.html` (original source; not the internal record) |
| Sentences | — | 1 (≤ 3) |
| Independent reviewer | pass | **pass** |
| Question / draft status | awaiting human review | `awaiting_human_review` / `in_review` |
| Routing note in customer text | no | no |

Reused reply (verbatim official SEBI text, synthetic question):

> A quick overview of the KYC process is as under: Document Submission: You need to provide proof
> of identity (such as PAN card or Aadhaar etc.) and proof of address (such as a utility bill or
> passport etc.).
>
> Source: https://investor.sebi.gov.in/kyc.html
> Last updated from sources: 2026-12-06

### Scenario E: invalid reuse (each case on a separate copy of the evaluation DB)

| Case | Decision | Reason |
|---|---|---|
| Valid control | accepted | approved_current_applicable |
| Pending | rejected | explainer_pending |
| Rejected | rejected | explainer_rejected |
| Superseded | rejected | explainer_superseded |
| Expired (approval invalidated) | rejected | approval_invalidated |
| Tampered content | rejected | content_hash_mismatch |
| Fixture approval in production mode | rejected | fixture_approval_not_allowed |
| Outdated source revision | rejected | source_revision_outdated |
| Stale source | rejected | source_stale |
| Wrong topic (NAV) | no_candidate | no_explainer_for_topic |
| Wrong scheme (scheme-specific key) | no_candidate | no_explainer_for_topic |
| Wrong plan | rejected | wrong_plan |
| Wrong facet (minimum SIP) | rejected | facet_not_covered |
| Insufficient (NRI qualifier) | rejected | question_qualifier_not_covered |
| Missing claim evidence | rejected | missing_claim_evidence |

**14/14 invalid cases were refused.** In the integration tests, each refused case also runs normal
retrieval (spy ≥ 1), and a reviewer-rejected canonical draft falls back to fresh retrieval.

### Totals

* External actions: `weekly_runs.external_actions` = 0, `execution_ledger` rows = 0, action
  authorizations = 0.
* Fresh retrieval calls across the whole demonstration: 19. These are the fresh-retrieval questions;
  the reused reply made 0.

## 4. Privacy canaries

`tests/integration/test_phase6_privacy_canary.py` pushes synthetic PAN, Aadhaar (spaced), account
number, OTP (spaced) and phone canaries through both loops, repeated twice. That covers queue
intake, the investor graph, frequency grouping, the weekly graph, explainer generation and
canonical reuse. Identifier-only inputs were rejected. Questions containing identifiers were stored
redacted, routed as account-specific, and **not counted**. The scan covered every table, every
runtime file and the logs: **0 canary hits**. The Phase 4 and Phase 5 canary tests still pass.

## 5. Investor regression after the paraphrase change

`phase6_investor_regression_v1.json` matches the Phase 5 regression on every metric: routing
**32/32**, factual 11/11, citations 11/11, holdout routing 16/16, reviewer detection 16/16, false
rejections 0, canary hits 0.

## 6. What is not measured

* Live Groq behaviour, for any agent.
* Real investor activity: no genuine questions exist yet.
* Production canonical reuse: there is no real approval until Phase 7.
* Grouping recall on a large or realistic question distribution.
