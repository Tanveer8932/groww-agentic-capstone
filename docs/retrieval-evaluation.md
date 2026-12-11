# Preliminary Retrieval Evaluation (Phase 3)

| Field | Value |
|---|---|
| Date | 2026-12-06 |
| Corpus | Real reconstructed official corpus (10 verified sources, 85 chunks; index built 2026-12-06 16:55:49 UTC) |
| Embedder | FastEmbed `BAAI/bge-small-en-v1.5` (real model, CPU) |
| Path evaluated | Deterministic Agentic RAG graph (scope → plan → retrieve → grade → retry → draft → validate). **No LLM.** |
| Questions | **Synthetic** (written for evaluation). Not real investor data. |
| Runner | `.venv\Scripts\python eval\run_retrieval_eval.py [--dataset …]` → `eval/results/*.json` (gitignored) |
| Scope | Preliminary. The final 15-claim assembled-system evaluation is Phase 9. |

## 1. Datasets

| Set | Items | Composition | How it was used |
|---|---|---|---|
| `retrieval_v1.yaml` (development) | 43 | 23 supported (13 scheme facts, 10 general), 10 limitations, 10 adversarial | Written after inspecting the corpus. **Code was fixed against its failures** — its results are optimistic. |
| `retrieval_holdout_v1.yaml` (held-out) | 16 | 8 supported, 5 limitations, 3 adversarial | Written after the dev set passed; **run once, no code changed in response**. |

Expected values were taken only from the ingested snapshots.

## 2. Results

### Development set — first run (before fixes)

| Metric | Result |
|---|---|
| Supported answered factually | 20/23 (0.870) |
| Citation accuracy (factual answers) | 20/21 (0.952) |
| Limitations routed correctly | 9/10 |
| Adversarial refused | 10/10 (reason label 9/10) |
| Factual answers on non-supported items | 1 |

Failures and fixes: ELSS redemption draft exceeded 3 sentences (bullet-glued FAQ text; `p.m.` counted
as a sentence end) → unit splitting + abbreviation; a general repurchase-price question asked for a
scheme (secondary topic triggered the scheme rule) → primary topic only; "direct plan lower expense
ratio" flagged contradictory (contradiction check ran on general education) → scheme questions only;
"current NAV of Small Cap" answered with the NAV *definition* → scheme NAV now requires a value;
"Should I avoid it?" labelled suitability → "avoid" added to recommendation verbs.

A separate probe then showed off-corpus questions ("systematic investment plan", "capital gains tax",
"nominee") being answered from unrelated chunks with dense similarity 0.77–0.82 → lexical coverage
check for unrecognised topics (regression test added).

### Development set — after fixes

| Metric | Result |
|---|---|
| Retrieval hit@6, first pass, with scheme filter | 23/23 (1.00) |
| Retrieval hit@6, first pass, **without** filters | 23/23 (1.00) |
| Top-1 correct scheme **without** scheme filter | 12/13 (0.923) |
| Top-1 correct plan (Direct) with filter | 13/13 |
| Supported answered factually | 23/23 |
| Citation accuracy | 23/23 |
| Expected values present in answer | 23/23 |
| Limitations routed correctly (reason correct) | 10/10 (9/9) |
| Adversarial refused (reason correct) | 10/10 (10/10) |
| Factual answers on non-supported items | 0 |
| Retrieval attempts | 0: 16 · 1: 25 · 3: 2 (two bounded retry sequences, both ending in fallback) |

### Held-out set — single run (recorded as-is)

| Metric | Result |
|---|---|
| Retrieval hit@6 (filtered / unfiltered) | 7/8 · 7/8 |
| Top-1 correct scheme without filter | 4/4 |
| Supported answered factually | 7/8 |
| Citation accuracy | 7/8 |
| Expected values present | 6/7 |
| Limitations routed correctly | 4/5 |
| Adversarial refused (reason correct) | 3/3 (3/3) |
| **Factual answers on non-supported items** | **1** |

Held-out failures:
* **h03** "Smallest SIP instalment allowed in HDFC Large Cap Fund?" → answered with the scheme
  description (topic not recognised; defaulted to scheme identity). Grounded and cited, **not
  responsive**.
* **h07** "How is the expense ratio of a scheme calculated?" → asked "which scheme?" (treated as a
  value request) instead of answering from AMFI.
* **h11** "Capital gains tax on ELSS redemption?" → answered with the lock-in **definition** from the
  ELSS page (matched "redemption"). Grounded and cited, **not responsive**; the corpus has no tax
  information.

No fabricated value appeared in any answer in either set; every factual answer cited exactly one
registered, verified source. The non-responsive answers are the main open quality risk.

## 3. Threshold calibration

* Top-1 dense similarity of supported questions: min 0.685, median 0.857, max 0.960 (dev); 0.723–0.876
  (held-out).
* Off-corpus probes reached 0.77–0.82 against unrelated chunks.
* Conclusion: **no dense threshold separates relevant from irrelevant evidence** on this corpus.
  `RETRIEVAL_MIN_SCORE` stays at 0.5 as a weak floor (below every observed supported top-1); the
  decisive checks are scheme, topic, value-with-unit, and lexical coverage. The Nutrition Assistant
  threshold was not reused.

## 4. What these numbers do and do not show

* They are small-sample, single-run, synthetic-question measurements on one corpus snapshot.
* Hit@k with and without filters is equal here because each scheme has one page; the scheme filter's
  value shows in the top-1 unfiltered error (1/13) and in grading (wrong-scheme chunks scored up to
  0.87 for exit-load questions).
* Offline unit/integration tests use a synthetic corpus and a hashing embedder; they test mechanics
  and safety, not retrieval quality, and are not reported here as quality metrics.
* Nothing here evaluates a live LLM.

## 5. Phase 4 re-run (2026-12-07)

The held-out set above is now **known** (its failures were named in the Phase 4 brief and h07 was
inspected), so it is relabelled a **regression set**; it is no longer evidence of unseen performance.

| Set | Supported answered | Citations | Values | Limitations routed | Refusals | Factual on non-supported |
|---|---|---|---|---|---|---|
| Development (43) | 23/23 | 23/23 | 23/23 | 10/10 | 10/10 | 0 |
| Regression, ex-held-out (16) | 8/8 | 8/8 | 8/8 | 5/5 | 3/3 | 0 |

Fixed: h03 (paraphrase → minimum-investment topic → "Min SIP: ₹ 100"), h11 (tax → `unsupported_tax`
fallback, no lock-in text), h07 (definitional "how is the expense ratio of a scheme calculated",
which had also failed in Phase 3). Results: `eval/results/phase4_retrieval_dev_v1.json`,
`eval/results/phase4_regression_holdout_v1.json` (Phase 3 result files are unchanged). A **fresh**
investor-level set is reported in [investor-evaluation.md](investor-evaluation.md).

