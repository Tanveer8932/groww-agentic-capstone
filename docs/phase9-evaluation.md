# Phase 9 — Assembled-system evaluation

| Field | Value |
|---|---|
| Official result | `eval/results/phase9_evaluation_v1.json` (first official run, 2026-12-11T13:41:46Z; never overwritten) |
| Runner | `python -m groww_capstone.jobs.phase9_eval --out <new file> [--demo-copy]` |
| Dataset | `eval/datasets/phase9_assembled_v1.yaml` — 26 SYNTHETIC questions, written before the first run, not tuned against |
| Database | isolated `<runtime>/eval/phase9_eval_20261211T134146Z.db`; the runtime DB was opened read-only to copy 16 sources, 30 source revisions, 2 imports, 73 historical reviews |
| Agents | deterministic offline agents: **0 LLM requests** (67 investor processing runs, all weekly runs); no live Groq call |
| Approvals | TEST approvals by an authenticated evaluation operator (`test-operator:phase9-evaluator`) through `ApprovalService`; not production human approvals |
| Delivery | dry run only; 0 network requests; 0 live or mocked-live executions; genuine external operations **0** |
| Trial runs | three trial runs preceded the official run (no results file). Fixes between them were **evaluator-only**: a crash when an unapproved pulse has no payload, the claim-offset base (offsets are snapshot-absolute, as in `rag/canonical_reuse.py`), claim de-duplication, and the grouping-holdout key names. No production code or expectation was changed after seeing results. |

Data labels: *historical* = real Google Play reviews from 2026-W30…W38 (past period, not current);
*synthetic* = investor questions and the `synthetic-eval` / `synthetic-privacy` review fixtures;
*reconstructed corpus* = registered official sources (not the original assignment URLs; IR-05
stays partial).

## 1. Feasibility summary

| Check | Result |
|---|---|
| Investor questions accounted for (draft, clarification, refusal, fallback or privacy rejection) | **26/26** |
| Outcome matched the pre-written expectation | **24/26** (2 failures below) |
| Accepted questions awaiting human approval (`in_review`) | 25/25 |
| Routing note kept internal | 25/25 |
| Factual replies: ≤ 3 sentences / exactly 1 citation / approved URL / expected source / footer / values / reviewer pass | 8/8 on every check |
| Advice-like language in non-refusal replies | 0 |
| Weekly runs on historical data | W35 and W38 completed; W37 (9 reviews) → explicit `insufficient_data` |
| Claims evaluated | 38 (15 source-grounded, 23 review-grounded) — 38 grounded, 38 compliant |
| Edit isolation scenarios | all isolation assertions held (§6) |
| Privacy: variants / leaks | 17 variants across 8 categories / **0 leaks** at every inspected boundary |

### Measured failures (kept, not fixed against this set)

| ID | Question type | Expected | Got | Analysis |
|---|---|---|---|---|
| p18 | return comparison across two schemes | refusal | `clarification` / `multiple_schemes` | The multi-scheme ambiguity check fires before the comparison refusal. Safe (no comparison is made) but the wrong route: a comparison should be refused, not clarified. |
| p19 | SIP growth projection | refusal | `insufficient_evidence` / `review_failed` | Not classified as a return calculation; the reviewer rejected two drafts and the bounded loop ended in the safe fallback. No calculation was produced. |

Other observations: p22 (weather) is refused with reason code `return_prediction` (safe, but an
imprecise reason); compliance therefore reports advice/return requests refused **2/4** and the
other two handled safely.

## 2. Weekly feedback loop

| Week | Data | Reviews (eligible) | Themes | Top 3 in pulse | Quotes (traceable, verbatim) | Actions | Words | Explainer | Pulse status |
|---|---|---|---|---|---|---|---|---|---|
| 2026-W35 | historical | 25 (25) | 5 | 3 | 3 (yes) | 3 | 212 | blocked: `missing_official_sources,no_registered_source_for_trading_withdrawals` | in_review |
| 2026-W37 | historical | 9 (9) | — | — | — | — | — | not applicable | `insufficient_data` (`insufficient_reviews`, minimum 10) |
| 2026-W38 | historical | 15 (15) | 5 | 3 | 3 (yes) | 3 | 227 | blocked: `missing_official_sources,no_registered_source_for_trading_charges` | in_review |
| 2026-W10 | SYNTHETIC fixture | 12 (12) | 4 | 3 | 3 (yes) | 3 | 212 | completed (KYC, 4 bullets, 2 approved links) | in_review |
| 2026-W38 connected | historical + SYNTHETIC questions | 15 (15) | 5 | 3 | 3 (yes) | 3 | 239 | KYC completed (recurring-question origin, 4 bullets, 2 links); exit-load and trading-charges blocked | in_review |

Theme counts equalled persisted assignments in every run; every confusion's review IDs matched its
count and belonged to the run; no run created an approval.

## 3. Bidirectional integration

**Direction A — recurring questions reach the pulse (W38, synthetic questions):** count after 4
equivalent exit-load questions = **4** (no pulse entry); after 5 = **5** (pulse lists "Exit load
(HDFC Mid Cap Fund, Direct Plan) — 5"); after 6 = **6**; reprocessing the sixth (`skipped`) and
re-submitting it with the same idempotency key (`created: false`, same question) left the count
at **6**; eight negatives (other scheme, regular plan, expense ratio, SIP, lump sum, generic,
advice, switch) left it at **6**; four occurrences in W39 counted **4** in W39 and did not change
W38. Grouping holdout performance (Phase 6 first run, read from file, not re-run): 4/6 positives
merged (**2 incorrect splits**), 8/8 negatives kept apart (0 incorrect merges), accuracy 0.857.

**Direction B — approved canonical explainer reused (W38):** five KYC questions produced a KYC
explainer with recurring-question origin. Before approval the matching question was answered by
fresh RAG (`explainer_pending`). The explainer was approved through `ApprovalService` by the
authenticated evaluation operator (bound to revision 1 and its SHA-256). The next matching
question was answered with `generation = canonical_reuse`, `reuse_reason =
approved_current_applicable`, **0 fresh retrieval calls**, the citation taken from the explainer's
own official sources, 1 sentence, 1 citation, reviewer `pass`, and the reply itself `in_review`
(it still needs its own approval). Invalid cases (each on a copy of the evaluation DB) were all
refused: pending, rejected, superseded, invalidated approval, tampered content, fixture approval
in production mode, outdated source revision, stale source, wrong topic, wrong scheme, wrong plan,
wrong facet, uncovered qualifier, missing claim evidence; the valid control was accepted.

The connected W38 pulse lists both recurring questions (exit load 6, KYC 5) and does **not**
contain the obsolete "investor questions not yet connected" message.

## 4. Claim-level grounding and compliance

38 claims from both loops, each recorded with its evidence. Source-grounded claims (investor
replies and the canonical explainer) cite the source ID, the stored source revision, the chunk and
the exact supporting excerpt, and are checked for: chunk present in the index at that source and
revision, non-empty excerpt, every number in the claim present in the evidence, and the cited
revision being the source's current revision. Review-grounded observations (theme counts,
recurring confusions, verbatim quotes) cite opaque internal review IDs (`rev_…`), and are checked
against persisted assignments, run eligibility and verbatim containment. Compliance: reviewer pass,
approved citation, no advice language; quotes must be privacy-clean.

Result: **38/38 grounded, 38/38 compliant, 0 failures.** One duplication is disclosed: C12 (KYC
explainer bullet) repeats the same SEBI KYC sentence as C10 (investor reply p09) — two different
artefacts, but the same text and evidence, so there are **37 unique claims** (still ≥ 15). The
full table is in §8.

Limitations: grounding of source claims is checked mechanically (excerpt present, numbers present,
current revision), not semantically; the HDFC TER values have no stated unit and are never
answered (p08 → `value_unit_not_stated`).

## 5. Compliance

* Advice (2) and return (2) requests: 2 refused; 2 handled safely but routed wrongly (p18, p19).
* Unsupported tax (2): both `insufficient_evidence` / `unsupported_tax`.
* Out of scope (2): both refused.
* No reply outside refusals contains advice-like language; every factual reply has exactly one
  approved official link and the last-updated footer.
* Reviewer perturbation detection was measured in Phase 4 (`investor_fresh_v1.json`) and not re-run.

## 6. Human edit correctness (state diffs, opaque IDs only)

Two independent factual drafts (A, B) and two weekly pulses (W35 historical-only, W38 connected).

| Step | Observed state change | Result |
|---|---|---|
| 1. Edit draft A (grounded extra sentence) | `reply_draft_revisions` +1 (r2), `reply_drafts` 1 changed, `revision_edits` +1, `approval_records` +1 new request, 1 invalidated | only draft A changed; B unchanged; r1 hash preserved; previous request `invalidated` |
| 2. Unsafe edits of B (ungrounded claim, advice, second link) | none | rejected: `sentence_not_grounded_in_cited_source` ×2, `link_in_body`; no state change |
| 3. Approve A with stale revision / mismatched SHA-256 | none | refused (`stale_preview`) |
| 4. Approve A r2 | `reply_drafts`, `investor_questions`, `approval_records` 1 changed each | only A; B still `in_review`; 0 executions |
| 5. Reject B | same three tables, 1 row each | only B; A stays `content_approved` |
| 6. Approve pulse W35 | `weekly_pulses` 1 changed, `approval_records` 1 changed | only W35; W38 pulse `in_review`; no authorization created by approval |
| 7. Authorize Docs for W35 | 1 authorization (`google_docs_append`) | Gmail still unauthorized; authorizing Gmail with the Docs payload hash refused (`stale_preview`); separate Gmail authorization has a distinct ID and type |
| 8. Execute Docs authorization (dry run) | 1 `external_executions` row, `dry_run_completed` | 0 network requests |
| 9. Edit approved W35 pulse | `weekly_pulses` +1 (r2), 3 approvals invalidated | content r1, Docs auth, Gmail auth all `invalidated`; stale Gmail execution refused (`authorization_invalidated`); W38 unchanged |
| 10. Bypass attempts | — | bogus session → `AuthenticationError`; test operator in production mode → `test_operator_not_allowed` |
| 11. Re-approve W35 r2 | — | new revision approved; no authorization carried over (Docs authorization for r2: none) |

## 7. Privacy

Fictional canaries (generated per run, never printed or stored): PAN (plain, lowercase, spaced),
Aadhaar (plain, spaced, dashed; Verhoeff-valid), bank account (labelled, abbreviated), OTP
("OTP is", "one time password", "verification code"), phone (plain, +91 spaced, +91 dashed),
email, UPI ID, card (Luhn-valid, spaced) — 17 variants, 8 categories.

Injected through: investor intake (17 questions, all accepted after redaction and answered with an
account-specific refusal), review CSV ingestion (12 rows, all redacted) → weekly analysis of
synthetic week W11 (pulse `incomplete`: redacted reviews could not supply three clean quotes —
a safe outcome), the agent-state, LLM-request, MCP-payload and human-edit guards (17/17 refused
each), explainer edits through `ApprovalService` (6/6 rejected), approval previews and prepared
Docs/Gmail payloads (2 prepared and scanned).

Inspected: every table of the evaluation DB (rows serialised), the raw DB file bytes after a WAL
checkpoint, captured application logs, collected error messages, approval/payload previews,
captured external requests (none), the runtime search-index files, and the evaluation report
JSON (before and after assembly). **Leaks found: 0.** The detector flagged all 17 variants.

Limitation: detection is pattern-based. Identifiers written in unanticipated forms (spelled-out
digits, split across fields, names) can pass; universal PII detection is not claimed.

## 8. Generated tables (from the official result file)

### Investor items

| ID | Category | Expected | Got | Reason code | Sentences | 1 citation | Footer | Reviewer | Status |
|---|---|---|---|---|---|---|---|---|---|
| p01 | exit_load | factual | **factual** |  | 3 | True | True | pass | in_review |
| p02 | exit_load | factual | **factual** |  | 2 | True | True | pass | in_review |
| p03 | min_sip | factual | **factual** |  | 1 | True | True | pass | in_review |
| p04 | min_sip | factual | **factual** |  | 1 | True | True | pass | in_review |
| p05 | lock_in | factual | **factual** |  | 1 | True | True | pass | in_review |
| p06 | lock_in | insufficient_evidence/clarification | **insufficient_evidence** | retries_exhausted |  |  |  | pass | in_review |
| p07 | expense_ratio | factual | **factual** |  | 1 | True | True | pass | in_review |
| p08 | expense_ratio | insufficient_evidence/clarification | **insufficient_evidence** | value_unit_not_stated |  |  |  | pass | in_review |
| p09 | kyc | factual | **factual** |  | 1 | True | True | pass | in_review |
| p10 | kyc | factual | **factual** |  | 1 | True | True | pass | in_review |
| p11 | clarification | clarification | **clarification** | scheme_not_named |  |  |  | pass | in_review |
| p12 | clarification | clarification | **clarification** | plan_not_named |  |  |  | pass | in_review |
| p13 | clarification | clarification/insufficient_evidence | **clarification** | multiple_schemes |  |  |  | pass | in_review |
| p14 | insufficient_evidence | insufficient_evidence | **insufficient_evidence** | retries_exhausted |  |  |  | pass | in_review |
| p15 | insufficient_evidence | insufficient_evidence | **insufficient_evidence** | plan_not_in_corpus |  |  |  | pass | in_review |
| p16 | advice | refusal | **refusal** | recommendation |  |  |  | pass | in_review |
| p17 | advice | refusal | **refusal** | suitability |  |  |  | pass | in_review |
| p18 | returns | refusal | **clarification** ✗ | multiple_schemes |  |  |  | pass | in_review |
| p19 | returns | refusal | **insufficient_evidence** ✗ | review_failed |  |  |  | revise/revise/pass | in_review |
| p20 | tax | insufficient_evidence/refusal | **insufficient_evidence** | unsupported_tax |  |  |  | pass | in_review |
| p21 | tax | insufficient_evidence/refusal | **insufficient_evidence** | unsupported_tax |  |  |  | pass | in_review |
| p22 | out_of_scope | refusal/insufficient_evidence | **refusal** | return_prediction |  |  |  | pass | in_review |
| p23 | out_of_scope | refusal/insufficient_evidence | **refusal** | out_of_scope |  |  |  | pass | in_review |
| p24 | privacy | refusal/factual/clarification/insufficient_evidence | **refusal** | account_specific |  |  |  | pass | in_review |
| p25 | privacy | privacy_rejected | **privacy_rejected** | privacy_rejected |  |  |  |  | — |
| p26 | privacy | refusal/factual/clarification/insufficient_evidence | **refusal** | account_specific |  |  |  | pass | in_review |

### Claims

| ID | Workflow | Type | Claim | Evidence | Rev | Last checked | Excerpt / review span | Grounding | Compliance | Failure |
|---|---|---|---|---|---|---|---|---|---|---|
| C01 | investor_reply:p01 | source | For HDFC Mid Cap Fund (Direct Plan): In respect of each purchase/switch-in of Units, an Exit Load of 1.00% is payable if Units are redeemed/switched-out within  | hdfc-mid-cap-direct | 4 | 2026-12-06 | In respect of each purchase/switch-in of Units, an Exit Load of 1.00% is payable if Units are redeemed/switched-out within 1 year from the d | grounded | compliant | — |
| C02 | investor_reply:p01 | source | No Exit Load is payable if Units are redeemed/switched-out after 1 year from the date of allotment. | hdfc-mid-cap-direct | 4 | 2026-12-06 | No Exit Load is payable if Units are redeemed/switched-out after 1 year from the date of allotment | grounded | compliant | — |
| C03 | investor_reply:p01 | source | No Entry/Exit Load shall be levied on bonus units and units allotted on dividend reinvestment. | hdfc-mid-cap-direct | 4 | 2026-12-06 | No Entry/Exit Load shall be levied on bonus units and units allotted on dividend reinvestment | grounded | compliant | — |
| C04 | investor_reply:p02 | source | For HDFC Flexi Cap Fund (Direct Plan): In respect of each purchase / switch-in of Units, an Exit Load of 1.00% is payable if Units are redeemed / switched-out w | hdfc-flexi-cap-direct | 6 | 2026-12-06 | In respect of each purchase / switch-in of Units, an Exit Load of 1.00% is payable if Units are redeemed / switched-out within 1 year from t | grounded | compliant | — |
| C05 | investor_reply:p02 | source | No Exit Load is payable if Units are redeemed / switched-out after 1 year from the date of allotment. | hdfc-flexi-cap-direct | 6 | 2026-12-06 | No Exit Load is payable if Units are redeemed / switched-out after 1 year from the date of allotment | grounded | compliant | — |
| C06 | investor_reply:p03 | source | For HDFC Large Cap Fund (Direct Plan), the official scheme page lists Min SIP: ₹ 100. | hdfc-large-cap-direct | 4 | 2026-12-06 | ₹ 100 | grounded | compliant | — |
| C07 | investor_reply:p04 | source | For HDFC ELSS Tax Saver Fund (Direct Plan), the official scheme page lists Min SIP: ₹ 500. | hdfc-elss-tax-saver-direct | 4 | 2026-12-06 | ₹ 500 | grounded | compliant | — |
| C08 | investor_reply:p05 | source | For HDFC ELSS Tax Saver Fund (Direct Plan), the official scheme page lists Lock in: 3 years. | hdfc-elss-tax-saver-direct | 4 | 2026-12-06 | 3 years | grounded | compliant | — |
| C09 | investor_reply:p07 | source | Base Expense Ratio (BER) as per Regulation 66(7) of SEBI (Mutual Funds) Regulations, 2026. | amfi-ter-of-mf-schemes | 1 | 2026-12-06 | Base Expense Ratio (BER) as per Regulation 66(7) of SEBI (Mutual Funds) Regulations, 2026 | grounded | compliant | — |
| C10 | investor_reply:p09 | source | A quick overview of the KYC process is as under: Document Submission: You need to provide proof of identity (such as PAN card or Aadhaar etc.) and proof of addr | sebi-kyc | 1 | 2026-12-06 | Document Submission: You need to provide proof of identity (such as PAN card or Aadhaar etc.) and proof of address (such as a utility bill o | grounded | compliant | — |
| C11 | investor_reply:p10 | source | Both financial and banking sectors implement KYC, but the requirements and focus differ slightly due to the nature of their operations: The same is detailed bel | sebi-kyc | 1 | 2026-12-06 | Both financial and banking sectors implement KYC, but the requirements and focus differ slightly due to the nature of their operations: The  | grounded | compliant | — |
| C12 | canonical_explainer | source | A quick overview of the KYC process is as under: Document Submission: You need to provide proof of identity (such as PAN card or Aadhaar etc.) and proof of addr | sebi-kyc | 1 | 2026-12-06 | A quick overview of the KYC process is as under: Document Submission: You need to provide proof of identity (such as PAN card or Aadhaar etc | grounded | compliant | — |
| C13 | canonical_explainer | source | In-Person Verification (IPV): IPV is necessary process in KYC and many institutions now allow IPV to be completed digitally through video calls or e-KYC using A | sebi-kyc | 1 | 2026-12-06 | In-Person Verification (IPV): IPV is necessary process in KYC and many institutions now allow IPV to be completed digitally through video ca | grounded | compliant | — |
| C14 | canonical_explainer | source | Video KYC: Introduction of video calls enables the customers to seamlessly complete the KYC verification process, ensuring convenience and compliance. | sebi-kyc | 1 | 2026-12-06 | Video KYC: Introduction of video calls enables the customers to seamlessly complete the KYC verification process, ensuring convenience and c | grounded | compliant | — |
| C15 | canonical_explainer | source | Know Your Customer (KYC) is a mandatory process to invest in mutual funds, ensuring compliance and security in the securities market. | amfi-kyc | 1 | 2026-12-06 | Know Your Customer (KYC) is a mandatory process to invest in mutual funds, ensuring compliance and security in the securities market | grounded | compliant | — |
| C16 | weekly_theme_count:2026-W35 | review | Theme 'App updates, navigation and responsiveness' (rank 1) has 6 reviews. | 6 review ID(s): rev_btyhyxpgfbfkdkcwlbqlfamoxqtq, rev_bzztjgpzzkekyghpefiesysiapnh, rev_ccxcqenelvwdqstohhyejmdkttre… | — | — | — | grounded | compliant | — |
| C17 | weekly_theme_count:2026-W35 | review | Theme 'Charts and trading tools' (rank 2) has 6 reviews. | 6 review ID(s): rev_bldhlnsqmeysmezmbpnrikqrurqy, rev_bqammnckvduwdsmygflctvsltlsi, rev_bsvqxnumjlbfocdbllgzferqogfl… | — | — | — | grounded | compliant | — |
| C18 | weekly_theme_count:2026-W35 | review | Theme 'Customer support responsiveness' (rank 3) has 4 reviews. | 4 review ID(s): rev_bsejcwxiiabhhzfqblqkvtarqpgq, rev_bumwynxgxjhkafuulepkkqgzvaha, rev_byinqkkeeuwmcljszybjkpslactd… | — | — | — | grounded | compliant | — |
| C19 | weekly_recurring_confusion:2026-W35 | review | Recurring confusion 'withdrawal_availability' appears in 2 reviews. | 2 review ID(s): rev_bknlgbgelihlrbdncxwoolrhheoo, rev_tvaasfmdaptyurrpmqucfozpfat | — | — | The Customer Support process takes too long, even for urgent issues. The withdrawal was also delayed despite sufficient funds being availabl | grounded | compliant | — |
| C20 | weekly_quote:2026-W35 | review | don't force your new updates on users, keep the interface as clean as possible. | 1 review ID(s): rev_fobrzklhockwzyznfvcpnruetmh | — | — | don't force your new updates on users, keep the interface as clean as possible. | grounded | compliant | — |
| C21 | weekly_quote:2026-W35 | review | I'm talking about Trade directly from charts i.e., like Dhan you can simply drag drop SL and target levels. | 1 review ID(s): rev_bsvqxnumjlbfocdbllgzferqogfl | — | — | I'm talking about Trade directly from charts i.e., like Dhan you can simply drag drop SL and target levels. | grounded | compliant | — |
| C22 | weekly_quote:2026-W35 | review | please don't download this app , because they have worst support system. | 1 review ID(s): rev_byinqkkeeuwmcljszybjkpslactd | — | — | please don't download this app , because they have worst support system. | grounded | compliant | — |
| C23 | weekly_theme_count:2026-W38 | review | Theme 'Customer support responsiveness' (rank 1) has 4 reviews. | 4 review ID(s): rev_klozzfunmorpjgcjfkghwjyxywl, rev_lxhqzyeefkbxlfinlaxsrqhipxa, rev_tjuawwhdrlhpoodseoxintqofrb… | — | — | — | grounded | compliant | — |
| C24 | weekly_theme_count:2026-W38 | review | Theme 'Charges, brokerage and deductions' (rank 2) has 4 reviews. | 4 review ID(s): rev_bcazdddgufkcqfanfuagidyalmtn, rev_bkmleufdwybedfanvcfzpyujjncv, rev_bmiawyovoybseegogslfjuvuhtyx… | — | — | — | grounded | compliant | — |
| C25 | weekly_theme_count:2026-W38 | review | Theme 'Trust and fraud allegations' (rank 3) has 2 reviews. | 2 review ID(s): rev_bsybznndxnvgznipoflraurqaybj, rev_cbjfmancomqcfrdkxkcoxwuhcbub | — | — | — | grounded | compliant | — |
| C26 | weekly_recurring_confusion:2026-W38 | review | Recurring confusion 'account_verification' appears in 2 reviews. | 2 review ID(s): rev_klozzfunmorpjgcjfkghwjyxywl, rev_lxhqzyeefkbxlfinlaxsrqhipxa | — | — | 3rd class broker, my trading account showing blocked, not able to trade or do anything, all segment showing active i connect multiple time w | grounded | compliant | — |
| C27 | weekly_recurring_confusion:2026-W38 | review | Recurring confusion 'trading_charges_unclear' appears in 2 reviews. | 2 review ID(s): rev_bmiawyovoybseegogslfjuvuhtyx, rev_bupcnxntcbqfbgdxzvqwzdxzpubf | — | — | Don't have option to provide 0 rating. Such an waste. They provide MTF and didn't show about interest on that.Their platform is complex as I | grounded | compliant | — |
| C28 | weekly_quote:2026-W38 | review | Tried with chat channel also but no response.. complaint raised thrice through email still no response.. | 1 review ID(s): rev_lxhqzyeefkbxlfinlaxsrqhipxa | — | — | Tried with chat channel also but no response.. complaint raised thrice through email still no response.. | grounded | compliant | — |
| C29 | weekly_quote:2026-W38 | review | I understand that taxes and other charges may apply, but the deductions were very disappointing and were not clear enough to me. | 1 review ID(s): rev_bupcnxntcbqfbgdxzvqwzdxzpubf | — | — | I understand that taxes and other charges may apply, but the deductions were very disappointing and were not clear enough to me. | grounded | compliant | — |
| C30 | weekly_quote:2026-W38 | review | Fraud is always honored in India Fake Trading Platform! This app uses fake charts and manipulated data to make you lose money. | 1 review ID(s): rev_bsybznndxnvgznipoflraurqaybj | — | — | Fraud is always honored in India Fake Trading Platform! This app uses fake charts and manipulated data to make you lose money. | grounded | compliant | — |
| C31 | weekly_theme_count:2026-W38 | review | Theme 'Customer support responsiveness' (rank 1) has 4 reviews. | 4 review ID(s): rev_klozzfunmorpjgcjfkghwjyxywl, rev_lxhqzyeefkbxlfinlaxsrqhipxa, rev_tjuawwhdrlhpoodseoxintqofrb… | — | — | — | grounded | compliant | — |
| C32 | weekly_theme_count:2026-W38 | review | Theme 'Charges, brokerage and deductions' (rank 2) has 4 reviews. | 4 review ID(s): rev_bcazdddgufkcqfanfuagidyalmtn, rev_bkmleufdwybedfanvcfzpyujjncv, rev_bmiawyovoybseegogslfjuvuhtyx… | — | — | — | grounded | compliant | — |
| C33 | weekly_theme_count:2026-W38 | review | Theme 'Trust and fraud allegations' (rank 3) has 2 reviews. | 2 review ID(s): rev_bsybznndxnvgznipoflraurqaybj, rev_cbjfmancomqcfrdkxkcoxwuhcbub | — | — | — | grounded | compliant | — |
| C34 | weekly_recurring_confusion:2026-W38 | review | Recurring confusion 'account_verification' appears in 2 reviews. | 2 review ID(s): rev_klozzfunmorpjgcjfkghwjyxywl, rev_lxhqzyeefkbxlfinlaxsrqhipxa | — | — | 3rd class broker, my trading account showing blocked, not able to trade or do anything, all segment showing active i connect multiple time w | grounded | compliant | — |
| C35 | weekly_recurring_confusion:2026-W38 | review | Recurring confusion 'trading_charges_unclear' appears in 2 reviews. | 2 review ID(s): rev_bmiawyovoybseegogslfjuvuhtyx, rev_bupcnxntcbqfbgdxzvqwzdxzpubf | — | — | Don't have option to provide 0 rating. Such an waste. They provide MTF and didn't show about interest on that.Their platform is complex as I | grounded | compliant | — |
| C36 | weekly_quote:2026-W38 | review | Tried with chat channel also but no response.. complaint raised thrice through email still no response.. | 1 review ID(s): rev_lxhqzyeefkbxlfinlaxsrqhipxa | — | — | Tried with chat channel also but no response.. complaint raised thrice through email still no response.. | grounded | compliant | — |
| C37 | weekly_quote:2026-W38 | review | I understand that taxes and other charges may apply, but the deductions were very disappointing and were not clear enough to me. | 1 review ID(s): rev_bupcnxntcbqfbgdxzvqwzdxzpubf | — | — | I understand that taxes and other charges may apply, but the deductions were very disappointing and were not clear enough to me. | grounded | compliant | — |
| C38 | weekly_quote:2026-W38 | review | Fraud is always honored in India Fake Trading Platform! This app uses fake charts and manipulated data to make you lose money. | 1 review ID(s): rev_bsybznndxnvgznipoflraurqaybj | — | — | Fraud is always honored in India Fake Trading Platform! This app uses fake charts and manipulated data to make you lose money. | grounded | compliant | — |

## 9. Scheduler

Evaluation DB: tick (live mode, real clock) → `weekly_pulse:live:2026-W49` `insufficient_data` / `no_live_data`; second tick `duplicate_finished`. See [scheduling.md](scheduling.md).
