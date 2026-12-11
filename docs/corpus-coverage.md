# Corpus Coverage — reconstructed official corpus

| Field | Value |
|---|---|
| Observed | 2026-12-06 (ingestion run at 16:55 UTC; index built 16:55:49 UTC) |
| Source of truth | `python -m groww_capstone.jobs.sources status` and `… coverage` (regenerate; this page is a dated record) |
| Extractor / chunker | `extract-6` / `chunk-2` · embedder `fastembed:BAAI/bge-small-en-v1.5` |

This is a **reconstructed** corpus (see [source-registry.md](source-registry.md)); it is not the
recovered Milestone 1 corpus. Full-text snapshots live only in the runtime directory and are **not
committed**: redistribution rights for full-text copies of these pages have not been established.

## 1. Source-by-source accessibility and verification (real fetches)

| Source | HTTP | Extraction | Status | Rev | Blocks / facts | Content SHA-256 (prefix) | Notable flags |
|---|---|---|---|---|---|---|---|
| hdfc-large-cap-direct | 200 | partial | **verified** | 4 | 23 / 5 | `0f22ee813f51bef7` | out-of-scope sections, placeholders, promotional text excluded; FAQ from structured data |
| hdfc-mid-cap-direct | 200 | partial | **verified** | 4 | 26 / 8 | `8f09984c725003a1` | same |
| hdfc-small-cap-direct | 200 | partial | **verified** | 6 | 31 / 6 | `1121cf7776a41b99` | same |
| hdfc-flexi-cap-direct | 200 | partial | **verified** | 6 | 35 / 6 | `50d5639b6d43c87d` | same |
| hdfc-elss-tax-saver-direct | 200 | partial | **verified** | 4 | 29 / 7 | `fff84fb2e2825e17` | same |
| amfi-expense-ratio | 200 | partial | **verified** | 1 | 9 / 3 | `578d99479ee3824d` | TER-limit table is an **image** (not extracted) |
| amfi-ter-of-mf-schemes | 200 | partial | **verified** | 1 | 12 / 0 | `6b2eb47459b971df` | `XX%` placeholder excluded; scheme TER data is behind an interactive form (not extracted) |
| amfi-kyc | 200 | partial | **verified** | 1 | 3 / 0 | `6acc1bbac02c25cd` | mostly a link page; one factual sentence |
| amfi-nav-redemption | 200 | partial | **verified** | 1 | 25 / 9 | `d1633018d19c990e` | illustrative example values marked non-answerable |
| sebi-kyc | 200 | partial | **verified** | 1 | 50 / 2 | `6e0f36411c2b75c5` | — |
| sebi-investor-education | 200 | **empty** | **failed** | — | 0 / 0 | — | link index only (PDF titles); no factual prose |

**Verified: 10 of 11.** Revisions above 1 on HDFC pages come from extractor fixes during
development (each content change creates a new revision; unchanged content maps back to its
existing revision — SEBI KYC demonstrated this).

### Access history (honest note)

A first probe on 2026-12-06 using the `requests` library received **HTTP 403 "Access Denied"** from
the HDFC site's CDN for all five scheme pages. The project's fetcher (httpx; same honest user agent;
it requests `robots.txt` first in the same session) then received **HTTP 200** on every run. No
user-agent spoofing, header tricks, CAPTCHA solving, or other bypass was used; the cause of the
difference was not verified. If access is denied again, the fetch is recorded as `access_denied` and
the source falls back to `stale`/`failed` — it is never bypassed.

## 2. Factual topic coverage per scheme

Value topics report whether an answerable **value with a stated unit** exists; other topics report
whether scheme-specific text exists.

| Topic | Large Cap | Mid Cap | Small Cap | Flexi Cap | ELSS Tax Saver |
|---|---|---|---|---|---|
| Scheme identity / category | scheme text | scheme text | scheme text | scheme text | scheme text |
| Plan identity (Direct) | page title + structured data | same | same | same | same |
| Expense ratio (TER) | **value, unit not stated** | **value, unit not stated** | **value, unit not stated** | **value, unit not stated** | **value, unit not stated** |
| Exit load | **value stated** (1.00% within 1 year; none after) | **value stated** | **value stated** | **value stated** | general education only |
| Lock-in | definition only (no value) | definition only | definition only | definition only | **value stated** (3 years) |
| Minimum investment | **value stated** (₹100) | **value stated** (₹100) | **value stated** (₹100) | **value stated** (₹100) | **value stated** (₹500) |
| NAV | definition only (`NA` placeholder on page) | same | same | same | same |
| Redemption | scheme FAQ text | scheme FAQ text | scheme FAQ text | scheme FAQ text | scheme FAQ text (cut-off times) |
| KYC | general education only | same | same | same | same |
| Fee definitions | scheme page definitions (entry load, TER) | same | same | same | same |
| Scheme restrictions | general education only | same | same | same | same |

Values in this table are quoted from the 2026-12-06 snapshots only to describe coverage; the system
answers from the snapshot at query time, never from this page.

### Unsupported or limited topics (system behaviour)

* **Scheme expense ratios**: each HDFC page shows a bare figure under "TER" with no unit; the page
  defines TER as "a percentage" only in a separate paragraph, which is not proof of the unit of that
  specific value. The system **does not** present it as a percentage and returns an explicit
  insufficient-evidence result (`value_unit_not_stated`) with the AMFI expense-ratio page as the
  educational link. *Phase 4:* the KIMs linked from the scheme pages state audited actual expenses per
  plan in % p.a. (FY ended 31 Mar 2026); they are registered with provenance but **not ingested**
  because their host's robots.txt answers 403 (see source-registry.md §5). Coverage is unchanged.
* **Lock-in for non-ELSS schemes**: the pages give only a generic definition (with an ELSS example),
  never a value for the scheme → fallback (fresh eval f07), never "no lock-in".
* **NAV values**: rendered client-side (`NA` in server HTML) → excluded as placeholders.
* **Regular Plans**: not registered → `plan_not_in_corpus`.
* **TER regulatory limits**: AMFI shows them as an image → not extracted.
* **Taxation, nominations, account servicing** (Phase 4): detected *before* retrieval and answered
  with a precise fallback ("tax rules are not covered by the official sources I use"), never with a
  nearby fact such as the lock-in. SIP mechanics and demat: not in the corpus → fallback.
* **Performance, returns, benchmark, portfolio, AUM, riskometer, suitability, "why invest"**:
  deliberately excluded from the answerable corpus at extraction time.

## 3. General education coverage

| Topic | Sources with indexed text |
|---|---|
| KYC (definition, documents, IPV, e-KYC, CKYC) | sebi-kyc, amfi-kyc |
| Expense ratio (definition, B30 additional 30 bps, disclosure, direct plan lower BER) | amfi-expense-ratio, amfi-ter-of-mf-schemes |
| NAV, sale price, redemption price formula, repurchase ≥ 95% of NAV, entry load abolished | amfi-nav-redemption |
| Fee components (BER, brokerage, transaction cost, statutory levies) | amfi-ter-of-mf-schemes |

## 4. Index

85 chunks from the 10 verified sources; `index verify` reports all snapshot hashes and chunk offsets
consistent and the index current (`index_outdated: false`).
