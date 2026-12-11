# Weekly Loop Evaluation (Phase 5)

| Field | Value |
|---|---|
| Date | 2026-12-07 |
| Data | **Real** historical Google Play reviews (73 stored; 2026-07-24 → 2026-09-19 IST) — historical, **not current** |
| Official evidence | Registered **reconstructed** corpus; 10 of 16 sources verified; KIM PDFs not ingested (robots 403, unchanged policy) |
| Agents | **Offline deterministic** (lexicon clustering, template actions, extractive explainer). No live LLM request was made; nothing here is live-model behaviour |
| External actions | None (approval_records = 0, execution_ledger = 0, `weekly_runs.external_actions` = 0) |
| Evidence files | `eval/results/weekly_historical_v1.json` (re-verified from stored rows by `eval/run_weekly_eval.py`), `eval/results/weekly_synthetic_smoke_v1.json` (SYNTHETIC reviews) |

**Caveat.** The clustering lexicon and confusion cues were written while reading these same 73
reviews (development data). These results show that the pipeline runs and its gates hold on real
data; they are not an unseen-data accuracy measurement. The 15-claim assembled-system evaluation is
Phase 9.

## Results

| Metric | 2026-W35 (primary) | 2026-W38 (secondary) |
|---|---|---|
| Selected period | Historical dataset: ISO week 2026-W35 (2026-08-24 to 2026-08-30, IST); not current data | Historical dataset: ISO week 2026-W38 (2026-09-14 to 2026-09-20, IST); not current data |
| Input reviews / eligible | 25 / 25 | 15 / 15 |
| Themes (≤ 5) | 5 | 5 |
| Top three (counts) | App updates, navigation and responsiveness **6**; Charts and trading tools **6**; Customer support responsiveness **4** | Customer support responsiveness **4**; Charges, brokerage and deductions **4**; Trust and fraud allegations **2** |
| Other themes | Payments and withdrawals 3; Investment product feature requests 3 | App updates… 2; Account access, KYC and verification 2 |
| Unclassified | 3 | 1 |
| Counts = persisted assignments | yes | yes |
| Quotes | 3/3 verbatim, hash-matched, quote-eligible, primary theme members | 3/3 (same checks) |
| Actions | 3, each with evidence review IDs | 3, each with evidence review IDs |
| Pulse words (≤ 250) | **207** | **222** |
| Recurring confusion | Withdrawal availability unclear (2 reviews; user experience) | Charges and deductions unclear (2) — selected; account verification (2) |
| Explainer topic | `general.withdrawal_availability` | `general.trading_charges_unclear` |
| Explainer outcome | **Blocked** — `missing_official_sources`, `no_registered_source_for_trading_withdrawals` | **Blocked** — `missing_official_sources`, `no_registered_source_for_trading_charges` |
| Explainer bullets / citations | 0 / 0 | 0 / 0 |
| Reviewer (pulse) | pass, 0 blocking findings | pass, 0 blocking findings |
| Terminal status | `awaiting_approval` (pulse pending human approval) | `awaiting_approval` |
| External action | none | none |

Why the explainers are blocked: the recurring confusions are about trading-account withdrawals and
equity brokerage/tax deductions. The verified corpus covers mutual-fund TER, NAV/redemption and
KYC; using AMFI's TER page to "explain" stock-trading deductions would be an irrelevant citation,
so the explainer is honestly blocked. W38's single KYC/PAN-update review does not make KYC
recurring (threshold 2), so a KYC explainer was not selected merely because it is answerable.

Live mode on the same database: `run --mode live --previous-week` (2026-W49) → `insufficient_data`
(`no_data`; no live CSV uploaded). Historical data was not substituted.

### Pulse — 2026-W35 (207 words, as stored; pending approval)

```markdown
# Groww Weekly Review Pulse: 2026-W35

**Historical dataset: ISO week 2026-W35 (2026-08-24 to 2026-08-30, IST); not current data.**
Eligible reviews analysed: 25 (public Google Play reviews, anonymised).

## Top themes
1. App updates, navigation and responsiveness: 6 reviews
2. Charts and trading tools: 6 reviews
3. Customer support responsiveness: 4 reviews
Themes found: 5; unclassified reviews: 3.

## Recurring confusion
Withdrawal availability unclear: 2 reviews (user-reported, not verified).

## What users say
- …"don't force your new updates on users, keep the interface as clean as possible."… (App updates, navigation and responsiveness)
- …"I'm talking about Trade directly from charts i.e., like Dhan you can simply drag drop SL and target levels."… (Charts and trading tools)
- "please don't download this app , because they have worst support system."… (Customer support responsiveness)

## Proposed actions (proposals, not commitments)
1. Audit the latest update for hidden navigation buttons and unwanted new controls; let users opt out of new interface elements.
2. Evaluate letting mobile users set and adjust stop-loss and target levels directly on charts.
3. Investigate support wait times and unanswered calls or chats; show ticket status and a clear escalation path.

## Recurring investor questions
Not yet connected (investor-question integration is a later phase).

## Data notes
- Historical sample; not current data.
- Themes: deterministic lexicon clustering (offline).
```

## Completed explainer — SYNTHETIC reviews only

`jobs.weekly smoke` (12 **synthetic** reviews, in-memory DB, real verified index read-only): three
synthetic reviews show KYC-document confusion → explainer `general.kyc` **completed**: 4 verbatim
bullets, 2 citations (`sebi-kyc` https://investor.sebi.gov.in/kyc.html, `amfi-kyc`
https://www.amfiindia.com/kyc, revision 1, last checked 2026-12-06), claim offsets, reviewer pass,
status `in_review` (pending). This demonstrates the completed path on real official evidence; it is
not a result on real reviews.

## Phase 4 KYC regression (f08 — known item, not unseen)

Root cause: the extractive drafter ignored the `kyc.documents` facet and picked a higher-scoring
"Video KYC" sentence, which the reviewer correctly rejected (`non_responsive_facet`). Fix: a facet
preference in `rag/drafting.py`; the reviewer is unchanged. Re-run written to
`eval/results/phase5_investor_regression_v1.json` (post-fix; the official first-run file
`investor_fresh_v1.json` — 30/32 — is untouched): routing 32/32, regression set 16/16, perturbations
16/16 detected, 0 false rejections; dev retrieval set unchanged (`phase5_retrieval_dev_v1.json`, no
failures). Because these items were seen before, none of this is an unseen evaluation.
