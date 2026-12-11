# Canonical Explainers (Phases 5–6)

| Field | Value |
|---|---|
| Status | Generation, validation, persistence (pending only), origin tracking and **validated investor-loop reuse implemented and tested** (Phase 6, isolated approval fixtures); the approval workflow is Phase 7 |
| Code | `feedback/explainer.py`, `feedback/reviewer.py::review_explainer`, `storage/weekly.py`, `rag/canonical.py`, `rag/canonical_reuse.py` |

## Principle

Reviews establish that a confusion **exists**; only registered, verified official documents
**explain** it. A review saying "they charge a fee" is never evidence that a fee exists.

## Generation

1. Input: the most-reported recurring confusion of the week (see weekly-feedback-loop.md §5).
2. No factual topic → **blocked** (`missing_official_sources` + reason, e.g.
   `no_registered_source_for_trading_charges`, `no_registered_source_for_trading_withdrawals`).
3. Candidate sources: registered, `verified` in the index manifest, **non-scheme** (generic
   AMFI/SEBI guidance is never presented as a scheme-specific fact), chunks tagged with the topic,
   last checked within `SOURCE_FRESHNESS_DAYS`. Fewer than two → blocked (`source_stale` if staleness
   is the cause).
4. Retrieval reuses the Agentic RAG components: `HybridRetriever` with an exact filter (one source,
   general scheme scope, the topic), then the RAG drafter's extractive sentence units.
5. A unit may become a bullet only if it is on topic, 8–55 words, not illustrative, has no number
   without a unit, no advice/recommendation/comparison/performance/return language, no link, no
   injection phrase, no identifier. The confusion's facet is preferred (KYC documents → a sentence
   naming documents/proofs) and must be covered.
6. Each of the two sources must contribute ≥ 1 on-topic bullet (no second citation "for the count").
   At most 4 bullets (≤ 6 allowed). Each bullet stores claim evidence: chunk ID, source revision,
   snapshot offsets (whitespace-tolerant match; every other character exact).
7. Output: `explainer_id = stable_id(topic_key, run_id)`, revision 1, status `in_review`
   (= pending approval), `approved_at` NULL, title/summary (code-owned), factual topic, scheme/plan
   (none for general), related confusion and review IDs, creation time, the two sources with
   revision and last-checked date.

## Independent validation

`review_explainer` re-checks: 1–6 bullets; exactly two distinct registered URLs equal to the
registry URL of the cited source; source verified; cited revision = current manifest revision;
last-checked date equals the manifest; freshness; each bullet maps to a chunk of one of the two
sources and is verbatim (else `claim_not_verbatim` or `unsupported_claim`); numbers with units are
in the evidence; conditions of the best-matching evidence line are kept (`omitted_condition`);
every bullet on topic and every source contributes an on-topic bullet (`irrelevant_source`);
scheme/plan identity (`generic_source_for_scheme_fact`, `scheme_source_in_general_explainer`,
`wrong_scheme`, `wrong_plan`); the facet asked by the confusion; advice/comparison/returns language
(reusing the investor reviewer's `_language`); links; privacy; and that nothing is approved
(`auto_approval_forbidden`). A failure persists the explainer outcome as **blocked** with codes and
the findings in `weekly_reviewer_findings`; no explainer row is written.

## Storage and lookup

`canonical_explainers` (+ run, confusion, title, summary, topic, scheme/plan, related reviews,
generation, verdict), `explainer_sources` (source revision row, URL, last-checked), and
`explainer_claims`. Content columns are append-only (trigger). Repository: `list_explainers(status,
topic_key)`, `explainer`, `explainer_sources`, `explainer_claims`.

`SqliteCanonicalExplainerLookup.find_approved(topic_key)` returns a match only when the explainer is
`approved` with an approval time, carries exactly two sources, each still `verified` and cited at its
**current** revision, and the topic key matches exactly. The match carries the original source IDs,
revisions and URLs. Tests approve explainers only inside isolated temporary databases.

## Results on real data

See [weekly-evaluation.md](weekly-evaluation.md): both historical weeks produced **blocked**
explainers (no registered official source covers trading-account withdrawals or equity trading
charges). A completed explainer was produced only from the **synthetic** smoke reviews (KYC
documents confusion) using the real verified `sebi-kyc` and `amfi-kyc` sources.

## Phase 6: origin from recurring investor questions

* Candidates, in priority order: the most-reported review confusion (merged with a triggered
  general question group on the same factual topic → origin `both`), then triggered question groups
  in rank order (origin `recurring_questions`). Up to three topics are attempted, stopping at the
  first draft. Every attempt is stored in `weekly_explainer_topics`; the first stays the primary
  outcome, so a blocked top topic is never silently replaced.
* A question group is evidence of **confusion**, never of a fact. Facts still come only from two
  registered, verified official sources, with claim evidence.
* Scheme-specific question groups are blocked
  (`scheme_specific_two_source_explainer_unavailable`): the corpus has one official page per scheme
  and plan.
* `canonical_explainers.origin` and `question_group_ids_json` are immutable (trigger).

## Phase 6: reuse in the investor loop

`rag/canonical_reuse.py::SqliteCanonicalReuse` is the reuse gate. It requires the approval-binding,
content-hash, source, claim and applicability checks listed in
[bidirectional-integration.md](bidirectional-integration.md). The Phase 5 `find_approved` lookup is
kept for compatibility, but the investor runtime now uses the validator. Production refuses
isolated test approval fixtures, and production has no approved explainer today, so production
reuse cannot occur before Phase 7.

## Phase 6 results (isolated demonstration, W38 historical reviews + synthetic questions)

A KYC explainer was completed with origin `recurring_questions`:

* 4 bullets with 4 claim-evidence rows;
* 2 official sources: `sebi-kyc` (https://investor.sebi.gov.in/kyc.html, revision 1) and `amfi-kyc`
  (https://www.amfiindia.com/kyc, revision 1), both last checked 2026-12-06;
* status `in_review`.

The W38 review confusion (trading charges) stayed **blocked**. After an isolated approval fixture, a
new KYC-documents question reused the explainer with 0 fresh retrieval calls and 1 citation (SEBI),
and the reviewer passed it. See [integration-evaluation.md](integration-evaluation.md).

## Official Groww source investigation (Phase 6)

These pages were checked read-only (robots.txt honoured, no authentication, no bypass):

| URL | Finding | Action |
|---|---|---|
| https://groww.in/robots.txt | `/help`, `/pricing` not disallowed for `*` | — |
| https://groww.in/pricing | 200; server-rendered "Brokerage Charges & Pricing"; equity brokerage, STT, stamp duty, exchange, SEBI and DP charge rows (column mapping not unambiguous in text form) | **Reported for approval**: `groww.in` is not an approved host; not registered |
| https://groww.in/help, /help/stocks, /help/payments | 200, but category labels only ("Withdrawal", "Charges"); article bodies not in the server response | Not usable |
| https://groww.in/charges, /p/brokerage-charges | 404 | — |

No official page explaining withdrawal availability or processing was readable, so the W35
withdrawal explainer stays blocked. If `groww.in/pricing` is approved, it must be kept separate from
mutual-fund fee education: an AMFI expense-ratio page never explains equity brokerage. A second
official source would still be needed for a two-link trading-charges explainer.

## Phase 7: publication, edits and delivery

* **Publication** — `ApprovalService.approve` on `canonical_explainer:<id>` (authenticated operator,
  exact revision + hash, integrity re-validated) sets `approved` / `approved_at`; it is then
  immediately eligible for reuse when every Phase 6 check passes. `withdraw` returns it to review.
* **Edits** — bullets must be verbatim spans of one of the two official sources at the current
  verified revision, on topic, with both sources still supporting a bullet; ≤ 6 bullets; a new
  revision (`author = human`) is created and earlier approvals are invalidated.
* **Delivery** — an approved explainer of the week's run is included in the Docs/Gmail package with
  its revision and hash in the authorization manifest; pending, rejected or blocked explainers are
  listed as *not included* (never silently represented as delivered).
* Demonstration (2026-W38, isolated DB, test approval): KYC explainer from `sebi-kyc` and `amfi-kyc`,
  4 bullets, 2 links; the trading-charges topic stays blocked (no registered source).
