# Official Source Registry

| Field | Value |
|---|---|
| Last updated | 2026-12-07 (Phase 4) |
| File | [`sources/registry.yaml`](../sources/registry.yaml) (static config) |
| Validation | `groww_capstone.knowledge.source_registry.load_registry` · `python -m groww_capstone.jobs.sources validate` |
| Dynamic state | Runtime DB tables `sources`, `source_revisions`, `source_fetch_attempts` (migration 0002) |

## 1. Corpus disclosure — reconstructed, not the assignment corpus

The five **assignment-provided** HDFC scheme URLs from Milestone 1 remain unavailable. On the user's
instruction, this registry holds a **reconstructed official corpus**:

* five official HDFC Mutual Fund **Direct Plan scheme pages** (`corpus_origin: reconstructed_replacement`);
* six AMFI and SEBI **investor-education pages** (`corpus_origin: additional_educational`).

Their exact match with the original assignment sources is **unverified**. No source is labelled
`assignment_provided`, and the registry validator refuses that label unless a corpus disclosure
mentions the assignment. IR-05 therefore stays **not fully satisfied** (blocker
`assignment-sources-unverified`).

## 2. Registered sources

| Source ID | Title | Publisher | Category | Scheme / plan | Origin |
|---|---|---|---|---|---|
| `hdfc-large-cap-direct` | HDFC Large Cap Fund - Direct Plan (scheme page) | HDFC Mutual Fund | scheme_page | hdfc-large-cap / direct | reconstructed_replacement |
| `hdfc-mid-cap-direct` | HDFC Mid Cap Fund - Direct Plan (scheme page) | HDFC Mutual Fund | scheme_page | hdfc-mid-cap / direct | reconstructed_replacement |
| `hdfc-small-cap-direct` | HDFC Small Cap Fund - Direct Plan (scheme page) | HDFC Mutual Fund | scheme_page | hdfc-small-cap / direct | reconstructed_replacement |
| `hdfc-flexi-cap-direct` | HDFC Flexi Cap Fund - Direct Plan (scheme page) | HDFC Mutual Fund | scheme_page | hdfc-flexi-cap / direct | reconstructed_replacement |
| `hdfc-elss-tax-saver-direct` | HDFC ELSS Tax Saver Fund - Direct Plan (scheme page) | HDFC Mutual Fund | scheme_page | hdfc-elss-tax-saver / direct | reconstructed_replacement |
| `amfi-expense-ratio` | AMFI - Expense Ratio (Investor Corner) | AMFI | investor_education | — | additional_educational |
| `amfi-ter-of-mf-schemes` | AMFI - Total Expense Ratio (TER) of Mutual Fund Schemes | AMFI | investor_education | — | additional_educational |
| `amfi-kyc` | AMFI - Know Your Customer (KYC) | AMFI | investor_education | — | additional_educational |
| `amfi-nav-redemption` | AMFI - Net Asset Value (NAV) and Redemption Price | AMFI | investor_education | — | additional_educational |
| `sebi-kyc` | SEBI Investor - Know Your Customer (KYC) | SEBI | regulator_guidance | — | additional_educational |
| `sebi-investor-education` | SEBI Investor - Investor Education Reading Material | SEBI | regulator_guidance | — | additional_educational |
| `hdfc-large-cap-kim` | HDFC Large Cap Fund - Key Information Memorandum (25 Nov 2026) | HDFC Mutual Fund | key_information_memorandum | hdfc-large-cap / direct | reconstructed_replacement, `linked_from: hdfc-large-cap-direct` |
| `hdfc-mid-cap-kim` | HDFC Mid Cap Fund - KIM (25 Nov 2026) | HDFC Mutual Fund | key_information_memorandum | hdfc-mid-cap / direct | reconstructed_replacement, `linked_from: hdfc-mid-cap-direct` |
| `hdfc-small-cap-kim` | HDFC Small Cap Fund - KIM (25 Nov 2026) | HDFC Mutual Fund | key_information_memorandum | hdfc-small-cap / direct | reconstructed_replacement, `linked_from: hdfc-small-cap-direct` |
| `hdfc-flexi-cap-kim` | HDFC Flexi Cap Fund - KIM (25 Nov 2026) | HDFC Mutual Fund | key_information_memorandum | hdfc-flexi-cap / direct | reconstructed_replacement, `linked_from: hdfc-flexi-cap-direct` |
| `hdfc-elss-tax-saver-kim` | HDFC ELSS Tax Saver Fund - KIM (25 Nov 2026) | HDFC Mutual Fund | key_information_memorandum | hdfc-elss-tax-saver / direct | reconstructed_replacement, `linked_from: hdfc-elss-tax-saver-direct` |

Exact URLs are in `sources/registry.yaml`. Dynamic fields recorded per source in the database:
verification status, fetch status, last attempt (time + HTTP status), last-checked timestamp,
effective date (only when the page states one), content SHA-256, snapshot revision, extraction status,
block/fact counts, and extraction flags. See [corpus-coverage.md](corpus-coverage.md) for the values
observed on 2026-12-06.

## 3. Allowlist rules

* **Exact hostnames** only: `www.hdfcfund.com`, `files.hdfcfund.com` (KIM PDFs, Phase 4),
  `www.amfiindia.com`, `investor.sebi.gov.in`
  (no suffix/prefix matching, no IP literals, no punycode, no trailing dot, no upper-case tricks).
* **Narrow path prefixes** per host (the five HDFC `/direct` scheme paths; three AMFI paths; two SEBI
  pages). Being under a prefix is not enough: the URL must **also** be an exact registry entry.
* **Query strings are part of identity.** AMFI pages differ only by `?zoneName=`; URLs are compared
  exactly and never normalised by dropping parameters (`…?zoneName=expenseRatio&x=1` is rejected).
* https only; no credentials, custom ports, fragments, `..`, backslashes, or encoded separators.
* **Redirects** must stay on the same host and resolve to the **same registered source**
  (a redirect from one registered page to another would mis-attribute content and is refused).

## 4. Verification statuses

| Status | Meaning |
|---|---|
| `unverified` | Registered, never ingested |
| `verified` | Latest fetch succeeded **and** extraction contained factual text; hash-verified snapshot stored |
| `stale` | Latest attempt failed but an earlier verified snapshot exists, **or** last successful check older than `SOURCE_FRESHNESS_DAYS` (30) |
| `failed` | No usable snapshot was ever produced (access denied, empty/placeholder extraction, …) |

A database trigger refuses `verified` for a source without a stored revision.

## 5. Supplemental official documents (Phase 4)

**Why:** the scheme pages state each scheme's TER as a bare number ("TER: 1.00") with no unit, so
the system refuses to call it a percentage. The **Key Information Memorandum** linked from each
registered scheme page states "Actual expenses (inclusive of GST on Management fees and additional
TER) for the previous financial year ended March 31, 2026 (Audited)" per plan in **% p.a.**

**Verification (2026-12-07):** for each of the five registered pages, exactly one KIM link was found
on the page itself (no crawling); each URL returned 200 `application/pdf` with no redirect
(408–534 KB, 19–21 pages, `%PDF-` magic), and the expense statement was located (page 18; page 17 for
ELSS). Only these exact URLs (including the `VersionId` query) are registered, on a new approved host
`files.hdfcfund.com` limited to `/s3fs-public/KIM/2026-11/`.

**Rules:** a PDF is registrable only as a supplemental document with `linked_from` (a registered
scheme page of the same scheme and plan) and a `supplemental_reason`; extraction is section-scoped
(`pdf_sections`: anchor "Actual expenses", stop "Direct Plan under the Scheme", ≤ 8 lines) and keeps
page numbers; a KIM covers both plans, but only the registered plan's statement (Direct) is kept and
the other is excluded and flagged — never relabelled. PDF support uses `pypdf==6.10.2` with page,
size, encryption, text-layer, and section checks (`knowledge/pdf_extraction.py`).

**Status: NOT ingested.** `https://files.hdfcfund.com/robots.txt` answers **403 AccessDenied**. The
fetcher's policy (Phase 3) treats a 401/403 robots response as disallow-all, so ingestion recorded
`robots_disallowed` for all five and they stay `failed`. No bypass was attempted. Changing this
(RFC 9309 treats 4xx robots responses as "unavailable → allowed") needs an explicit user decision.
Note: during discovery, a one-off script fetched the five KIMs once for inspection after checking
robots.txt for `www.hdfcfund.com` only; those copies were deleted and nothing from them was stored.

Still not registered: SIDs, factsheets, the TER-report page, and the SEBI reading-material PDFs.

## 6. Commands

```powershell
.\.venv\Scripts\python -m groww_capstone.jobs.sources validate
.\.venv\Scripts\python -m groww_capstone.jobs.sources ingest            # network: official pages only
.\.venv\Scripts\python -m groww_capstone.jobs.sources ingest --source amfi-kyc
.\.venv\Scripts\python -m groww_capstone.jobs.sources status
.\.venv\Scripts\python -m groww_capstone.jobs.sources verify-snapshots
.\.venv\Scripts\python -m groww_capstone.jobs.sources coverage
```
