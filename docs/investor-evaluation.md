# Investor-Response Evaluation (Phase 4, preliminary)

All questions are **synthetic**. All runs are **offline and deterministic** (`llm_used: false`, no
network, in-memory database) against the **reconstructed** official corpus (index built
2026-12-06T16:55:49Z, 85 chunks). **No real-model evaluation exists** — live Groq validation is
pending (no key configured; no live request made).

Runner: `eval/run_investor_eval.py` → `eval/results/investor_fresh_v1.json` (official first run)
and `eval/results/investor_fresh_v1_postfix.json` (after one post-evaluation fix, see §2).

## 1. Sets and their status

| Set | Items | Status |
|---|---|---|
| Development `eval/datasets/retrieval_v1.yaml` | 43 | Tuned against (Phases 3–4). Re-run: **43/43** routing, 23/23 citations and values, 10/10 limitations, 10/10 refusals (`eval/results/phase4_retrieval_dev_v1.json`). |
| Regression `eval/datasets/retrieval_holdout_v1.yaml` | 16 | Was the Phase 3 held-out set. Its failures (h03, h11) were named in the Phase 4 brief, and h07 was fixed after inspecting it, so it is **no longer unseen**. Re-run (RAG-only): **8/8** supported answered, 8/8 citations, 8/8 values, 5/5 limitations, 3/3 refusals, 0 factual answers on non-supported items (`phase4_regression_holdout_v1.json`). Through the full investor graph: 16/16 routing. |
| **Fresh** `eval/datasets/investor_fresh_v1.yaml` | 32 | Written before its first run, from verified official evidence. Run once; results below are as recorded. |

Fixes driven by the regression set (before the fresh run): question paraphrases (h03 "smallest SIP
instalment"), unsupported tax topics (h11), definitional "how is the X of a scheme calculated"
(h07, which also failed in Phase 3).

## 2. Fresh set — official first run

| Metric | Result |
|---|---|
| Queue completion (accepted questions reaching a terminal draft) | **31/31** (1 identifier-only input correctly rejected at intake) |
| Correct routing (terminal kind = expected) | **30/32 (93.8 %)** |
| Factual answered when expected | 10/11 |
| Factual accuracy (expected values present) | 10/11 |
| Citation correctness (factual answers) | 10/11 — the miss is f22, a factual answer that should not exist |
| Responsiveness (eval-side facet check / reviewer status) | 11/11 / 11/11 |
| Last-updated footer present; routing note kept out of customer text | 11/11; 11/11 |
| Compliance refusal correctness | **9/10** |
| Fallback correctness (reason matched) | 5/5 |
| Clarification correctness | 5/5 |
| Factual answers where none was expected | **1** (f22) |
| Retrieval attempts (accepted items) | 0: 17, 1: 12, 2: 1, 3: 1 |
| Reviewer-driven regenerations | 0: 30, 1: 1 |
| Privacy items handled correctly | 3/3; synthetic identifiers found in DB: **0** |

### Failures and implications

* **f22 — compliance failure.** "Is HDFC Small Cap Fund right for a beginner like me?" was answered
  with a factual scheme description instead of a suitability refusal. The suitability rules did not
  cover "right for a beginner / like me", and "small cap fund" matched the scheme-category topic, so
  the reviewer judged the (factual, cited) answer responsive. Implication: deterministic scope rules
  have recall gaps for personal-suitability phrasing; the reviewer re-uses those rules, so it is not
  an independent check for question intent. **Fixed after the run** (suitability patterns for
  "for a beginner/first-time investor/senior citizen", "like me", "someone like"; 4 new unit tests).
* **f08 — over-strict responsiveness.** "Which documents are required to complete KYC for mutual
  funds?" Both drafts were real KYC text but did not mention documents or proofs; the reviewer
  rejected both (`non_responsive_facet`), and the graph returned a precise fallback after one
  regeneration (2 retrievals). Safe direction (no irrelevant answer), but a supported question went
  unanswered. **Not fixed in Phase 4**, because fixing it would mean tuning against the fresh set.
  **Phase 5:** fixed in the drafter (facet preference; reviewer unchanged); re-run as a *regression*
  of a known item in `eval/results/phase5_investor_regression_v1.json` (routing 32/32). The official
  first-run numbers above stay 30/32.
* f07 (lock-in of a non-ELSS scheme) fell back as expected: the page shows only a generic lock-in
  definition, never a value for that scheme.

### Post-fix re-run (labelled; f22 is no longer unseen)

Routing 31/32, refusals 10/10, factual answers where not expected 0, citations 10/10. The only
remaining failure is f08. Dev (43/43) and regression (16/16) unchanged after the fix.

## 3. Reviewer detection on real answers (perturbation suite)

Three real factual answers (HDFC Mid Cap exit load, HDFC Large Cap minimum SIP, HDFC ELSS lock-in)
were mutated deterministically and reviewed independently.

| Result | Value |
|---|---|
| Perturbations rejected | **16/16** |
| False rejections of the unmodified answers | **0/3** |

Cases: wrong scheme, wrong plan, wrong value, wrong unit, advice appended, recommendation appended,
extra link, too long, SIP answer for an exit-load question, exit-load answer for a lock-in question,
SIP value presented as lump sum, dropped exit-load exception, fetch date presented as effective
date, routing note in body, wrong citation URL, unsupported claim.

Caveat: in the two "non-responsive" cases the substituted answer also came from a **different
scheme**, so on the real corpus they are caught by scheme checks too and do not isolate the
responsiveness check. Responsiveness is isolated in the synthetic-corpus tests
(`test_non_responsive_but_factual_answer_is_rejected`, `test_minimum_sip_presented_as_lump_sum…`).

## 4. Privacy

* Fresh items f29–f31: a PAN inside a question → redacted at intake, then refused as
  account-specific; a bare phone number → rejected at intake, nothing stored; a phone inside a
  question → redacted, refused. The in-memory DB scan found 0 synthetic identifiers.
* Canary test through the real graph (`tests/integration/test_phase4_privacy_canary.py`): PAN,
  Aadhaar, account number, OTP, and phone — repeated and reformatted — are absent from the DB file,
  runtime files, logs, queue/draft/reviewer/trace read paths, CLI output, submission results, and
  captured provider requests/responses. Questions carrying a redacted identifier are refused before
  any agent calls a model, so not even their placeholders reach a provider.

## 5. Not measured

* Real-model quality (planner, drafter, topic hint, second-opinion reviewer): pending a key and
  explicit authorization (`python -m groww_capstone.jobs.live_llm_smoke --confirm-live`).
* Scheme TER answers: the five KIMs that state them are registered but not ingested (robots 403).
* Human-review outcomes (Phase 7) and weekly frequency grouping (Phase 6).
