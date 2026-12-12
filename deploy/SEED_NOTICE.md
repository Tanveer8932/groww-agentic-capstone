# Notice — third-party official content in the deployment seed

`deploy/seed/` seeds a fresh deployment volume (rebuilt by `deploy/make_seed.py`, which replaces that folder, so this notice lives beside it). It contains sanitized extracts of **10 public official
web pages** captured during Phase 3, kept so that a fresh volume reproduces the evaluated demo:

* `deploy/seed/sources/snapshots/` — extracted text, facts and hashes of each page revision;
* `deploy/seed/index/chunks.jsonl` — retrieval chunks derived from the same text;
* `deploy/seed/demo/phase9_demo.db` — the labelled demonstration DB, whose drafts quote short cited sentences.

| Publisher | Source IDs |
|---|---|
| HDFC Asset Management Company (HDFC Mutual Fund) | `hdfc-elss-tax-saver-direct`, `hdfc-flexi-cap-direct`, `hdfc-large-cap-direct`, `hdfc-mid-cap-direct`, `hdfc-small-cap-direct` |
| Association of Mutual Funds in India (AMFI) | `amfi-expense-ratio`, `amfi-kyc`, `amfi-nav-redemption`, `amfi-ter-of-mf-schemes` |
| Securities and Exchange Board of India (SEBI) | `sebi-kyc` |

**Rights.** All rights in that content remain with its publishers. No reuse licence was found for
these pages, and this project claims none. The extracts are included only for the non-commercial,
educational purpose of reproducing a graded capstone demonstration, each with its official URL.
This project is **not affiliated with** Groww, HDFC Mutual Fund, AMFI or SEBI.

**Not extended.** The 28 pages added in Phase 11 are not stored here. The deployment fetches them
itself from the official sites (robots.txt honoured), and the repository holds only their URLs and
content hashes (`deploy/corpus/corpus_v2.json`).

**Removal on request.** A publisher can ask for removal by opening an issue on this repository.
Removal steps are in `docs/submission.md` → *Seed snapshot redistribution*. Deleting these files
from the current branch does not erase them from Git history. Purging history needs a force-push,
and only the repository owner can authorize it explicitly.
