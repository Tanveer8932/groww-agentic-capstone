"""Generate ``docs/SOURCE_MANIFEST.md`` from recorded evidence (Phase 11).

    .venv\\Scripts\\python eval\\make_source_manifest.py [--out docs/SOURCE_MANIFEST.md]

Every count and status comes from the source registry (``sources/registry.yaml``), the runtime
database (``sources``, ``source_revisions``, ``source_fetch_attempts``) and the verified index
manifest — nothing is typed by hand except the short human "covered topics" labels below, which
summarise the content review of each page. Read-only; no network.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from groww_capstone.config import load_settings
from groww_capstone.knowledge.index import load_index
from groww_capstone.knowledge.source_registry import default_registry_path, load_registry

ROOT = Path(__file__).resolve().parents[1]
REPO = "https://github.com/Tanveer8932/groww-agentic-capstone/blob/main/"

#: Human summary of what each page covers (from the content review; descriptive only).
TOPICS = {
    "hdfc-large-cap-direct": "scheme facts: exit load, minimum SIP / lump sum, category, TER (no unit)",
    "hdfc-mid-cap-direct": "scheme facts: exit load, minimum SIP / lump sum, category, TER (no unit)",
    "hdfc-small-cap-direct": "scheme facts: exit load, minimum SIP / lump sum, category, TER (no unit)",
    "hdfc-flexi-cap-direct": "scheme facts: exit load, minimum SIP / lump sum, category, TER (no unit)",
    "hdfc-elss-tax-saver-direct": "scheme facts: 3-year lock-in, minimum SIP, exit load, category",
    "amfi-expense-ratio": "expense ratio / TER definition and regulation",
    "amfi-ter-of-mf-schemes": "TER disclosure (definition; scheme data is behind a form)",
    "amfi-kyc": "KYC requirement (link page; one factual sentence)",
    "amfi-nav-redemption": "NAV, sale and redemption price, applicable NAV",
    "sebi-kyc": "KYC process, documents, KRA, in-person verification",
    "amfi-mfsh-redemption-costs": "exit load mechanics, redemption costs, STT",
    "amfi-mfsh-scheme-expenses": "scheme expenses, SEBI expense limits, where actual expenses are disclosed",
    "amfi-mfsh-nav": "net asset value definition",
    "amfi-mfsh-elss": "ELSS definition, 3-year lock-in from allotment, SIP in ELSS",
    "amfi-mfsh-withdrawal-timing": "redemption process: offline form, online, registrars",
    "amfi-mfsh-redemption-frequency": "redemption frequency, liens, closed-end schemes, where to redeem",
    "amfi-mfsh-withdrawal-process": "redemption credit timing (3-4 working days), instant redemption",
    "amfi-mfsh-missed-sip": "missed SIP instalments, cancellation after 3 consecutive misses",
    "amfi-mfsh-sip-amount-change": "changing the SIP amount, SIP top-up",
    "amfi-mfsh-factsheet": "what a factsheet contains",
    "amfi-mfsh-investment-tenure": "minimum and maximum investment tenure",
    "amfi-mfsh-direct-plans": "how to invest in Direct Plans (product / plan confusion)",
    "amfi-mfsh-equity-funds": "equity fund definition and categories (terminology)",
    "amfi-mfsh-amc": "asset management company: role, regulation, investing steps, KYC documents",
    "amfi-mfsh-minors": "minor investors, guardian, minor-to-major change",
    "amfi-mfsh-dividend": "mutual fund dividend / IDCW mechanics, growth vs payout",
    "amfi-mfsh-bank-account": "bank account, KYC/CKYC, PAN, Aadhaar requirements",
    "amfi-mfsh-nri": "NRI / PIO eligibility, KYC, repatriation",
    "amfi-mfsh-amc-closure": "AMC shutdown or acquisition: process, exit without load",
    "hdfc-glossary-a": "terminology: AMC, arbitrage, asset allocation, average maturity",
    "hdfc-glossary-d": "terminology: debt fund, derivatives, diversification, IDCW",
    "hdfc-glossary-e": "terminology: expense ratio, equity fund, ex-dividend date",
    "hdfc-glossary-k": "terminology: KYC",
    "hdfc-glossary-l": "terminology: load (entry/exit), liquidity",
    "hdfc-glossary-m": "terminology: management fee, money market fund, mutual fund",
    "hdfc-glossary-n": "terminology: NAV, NFO, net worth",
    "hdfc-glossary-r": "terminology: redemption, rupee cost averaging, record date, risk",
    "hdfc-glossary-s": "terminology: SIP, SWP, sectoral fund, securities",
}
#: Pages fetched and content-reviewed on 2026-12-11 but NOT registered (never counted).
EXCLUDED = [
    ("https://www.mutualfundssahihai.com/en/kyc", "extraction `layout_changed` (script-rendered)"),
    ("https://www.mutualfundssahihai.com/en/glossary", "`dynamic_placeholder` (script-rendered)"),
    ("https://www.mutualfundssahihai.com/en/kyc-check", "`layout_changed` (interactive tool)"),
    ("https://www.mutualfundssahihai.com/en/how-direct-plan-different-regular-plan",
     "extractor excluded the whole page as comparison content (`empty`)"),
    ("https://www.mutualfundssahihai.com/en/what-rupee-cost-averaging", "extraction `empty`"),
    ("https://www.mutualfundssahihai.com/en/sip-and-how-it-works", "hub page with truncated teasers"),
    ("https://www.mutualfundssahihai.com/en/more-about-mutual-funds", "hub page with truncated teasers"),
    ("https://www.mutualfundssahihai.com/en/what-systematic-transfer-plan",
     "illustration assumes a 5% annual return (return figure)"),
    ("https://www.mutualfundssahihai.com/en/what-is-systematic-withdrawal-plan-swp",
     "suitability and fund-selection steps"),
    ("https://www.mutualfundssahihai.com/en/what-difference-between-growth-and-dividend-options",
     "'which is better' framing"),
    ("https://www.mutualfundssahihai.com/en/what-difference-between-sip-and-mutual-fund",
     "promotional return language"),
    ("https://www.mutualfundssahihai.com/en/can-i-start-rs-500-and-keep-adding", "promotional claim"),
    ("https://www.mutualfundssahihai.com/en/how-can-i-track-my-investments-regular-basis",
     "analogy only; little factual content"),
    ("https://www.mutualfundssahihai.com/en/can-i-change-tenure-my-investment-after-ive-started-investing",
     "promotional content"),
    ("https://www.mutualfundssahihai.com/en/how-safe-are-direct-mutual-fund-platforms-invest",
     "advisory statements"),
    ("https://www.mutualfundssahihai.com/en/what-documents-are-provided-proof-my-investment-mutual-funds",
     "account statements are a deliberately unsupported topic"),
    ("https://www.mutualfundssahihai.com/en/why-nomination-important-mutual-funds-and-what-process-it",
     "nomination is a deliberately unsupported topic"),
    ("https://www.mutualfundssahihai.com/en/what-are-mid-cap-funds (also small-cap, large-cap vs "
     "blue-chip, multi-cap vs flexi-cap)",
     "unreachable: their names are aliases of the registered HDFC schemes, so scheme routing applies"),
    ("https://investor.sebi.gov.in/consolidated_account_statement.html",
     "account statements are a deliberately unsupported topic"),
    ("https://investor.sebi.gov.in/market-nomination.html", "nomination is unsupported"),
    ("https://investor.sebi.gov.in/personalinvestments.html", "overview page; no factual content"),
    ("https://www.hdfcfund.com/glossary/{b,c,f,i,p,t}", "terms outside the support scope"),
    ("https://groww.in/pricing", "brokerage/stock pricing (not mutual-fund scope); not an approved host"),
    ("https://groww.in/help/*", "article bodies are not server-rendered"),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "SOURCE_MANIFEST.md")
    args = ap.parse_args(argv)
    settings = load_settings()
    registry = load_registry(default_registry_path())
    index = load_index(settings.index_dir, registry=registry)
    chunks = Counter(c.source_id for c in index.chunks)
    tags: dict[str, set[str]] = defaultdict(set)
    for c in index.chunks:
        tags[c.source_id].update(c.topics)
    meta = {s["source_id"]: s for s in index.manifest["sources"]}
    db = settings.resolved_runtime_dir / "capstone.db"
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    status = {r["source_id"]: dict(r) for r in con.execute("SELECT * FROM sources")}
    last = {}
    for r in con.execute("SELECT * FROM source_fetch_attempts ORDER BY attempt_id"):
        last[r["source_id"]] = dict(r)
    con.close()

    used, unused = [], []
    for s in registry.sources:
        st = status.get(s.source_id, {})
        m = meta.get(s.source_id)
        row = {"s": s, "st": st, "m": m, "att": last.get(s.source_id, {}),
               "chunks": chunks.get(s.source_id, 0)}
        (used if m and st.get("verification_status") == "verified" and row["chunks"] else
         unused).append(row)

    hosts = Counter(s.official_url.split("/")[2] for s in registry.sources)
    L: list[str] = []
    a = L.append
    a("# Source Manifest — official sources used by Groww Support Intelligence")
    a("")
    a("> Generated by `eval/make_source_manifest.py` from the source registry, the runtime "
      "database and the verified index manifest. Do not edit counts by hand.")
    a("")
    a("**Corpus disclosure.** This is a *reconstructed* official corpus. The five original "
      "assignment-provided HDFC scheme URLs were never available to this project; the five HDFC "
      "Direct Plan scheme pages below are official replacements whose exact match with the "
      "original Milestone 1 sources is unverified. No source is labelled assignment-provided. "
      "Every other source is an additional official educational page (AMFI, SEBI, HDFC Mutual "
      "Fund glossary).")
    a("")
    a("## 1. Totals")
    a("")
    a("| Measure | Count |")
    a("|---|---|")
    a(f"| Unique official URLs registered | **{len(registry.sources)}** |")
    a(f"| Successfully verified sources | **{sum(1 for r in used + unused if r['st'].get('verification_status') == 'verified')}** |")
    a(f"| Ingested and indexed sources (used for answers) | **{len(used)}** |")
    a(f"| Total indexed chunks | **{len(index.chunks)}** |")
    a(f"| Registered but not used (blocked / failed) | {len(unused)} |")
    a(f"| Index built | {index.manifest['built_at']} · embedder `{index.manifest['embedder']}` · "
      f"extractor `{index.manifest['extractor_version']}` · chunker "
      f"`{index.manifest['chunker_version']}` |")
    a(f"| Approved hosts | {', '.join(f'`{h}` ({n})' for h, n in sorted(hosts.items()))} |")
    a("")
    a("Publishers of used sources: " + ", ".join(
        f"{p} ({n})" for p, n in Counter(r["s"].publisher for r in used).most_common()) + ".")
    a("")
    a("## 2. Successfully used sources (verified, ingested, indexed)")
    a("")
    a("Revision = immutable snapshot revision in the database; SHA-256 = content hash of the "
      "extracted snapshot (first 12 hex). *Last checked* = last successful fetch (UTC). Every "
      "URL is an exact registry entry; robots.txt was honoured for every host.")
    a("")
    a("| # | Source ID | Title | Publisher | Official URL | Category | Covered topics | "
      "Verification | Last checked | Ingestion | Index | Chunks | Revision | SHA-256 | Origin |")
    a("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for i, r in enumerate(used, 1):
        s, m = r["s"], r["m"]
        a(f"| {i} | `{s.source_id}` | {s.title} | {s.publisher} | <{s.official_url}> | "
          f"{s.category.value} | {TOPICS.get(s.source_id, '—')} | verified | "
          f"{m['last_checked_at'][:10]} | {m['extraction_status']} extraction (HTTP "
          f"{r['att'].get('http_status')}) | indexed | {r['chunks']} | r{m['revision']} | "
          f"`{m['snapshot_sha256'][:12]}` | {s.corpus_origin.value} |")
    a("")
    a("## 3. Registered but NOT used (not counted as used sources)")
    a("")
    a("| Source ID | Official URL | Status | Last attempt | Reason |")
    a("|---|---|---|---|---|")
    for r in unused:
        s, att = r["s"], r["att"]
        why = {"robots_txt": "`files.hdfcfund.com/robots.txt` answers 403; treated as "
                             "disallow-all (no bypass)",
               "extraction_empty": "link index only (PDF titles); no factual prose"}.get(
            att.get("reason_code") or "", att.get("reason_code") or "—")
        a(f"| `{s.source_id}` | <{s.official_url}> | {r['st'].get('verification_status')} "
          f"({att.get('fetch_status')}) | {str(att.get('attempted_at'))[:10]} | {why} |")
    a("")
    a("## 4. Candidate pages reviewed and excluded (never registered, never counted)")
    a("")
    a("Fetched through the project's own fetcher (robots.txt honoured) and content-reviewed on "
      "2026-12-11. Excluded to protect retrieval quality and compliance:")
    a("")
    a("| Page | Reason excluded |")
    a("|---|---|")
    for url, why in EXCLUDED:
        a(f"| {url} | {why} |")
    a("")
    a("## 5. Provenance, integrity and redistribution")
    a("")
    a("* **Allowlist.** A URL is used only if it is an exact entry in "
      f"[`sources/registry.yaml`]({REPO}sources/registry.yaml) on an approved host and path "
      "prefix (query strings are part of identity). Redirects must stay on the same registered "
      "source.")
    a("* **Snapshots.** Each verified fetch stores a sanitized extraction (never raw HTML) as an "
      "immutable revision with a SHA-256 content hash; the index manifest records the revision "
      "and hash of every indexed source and is re-verified on load.")
    a("* **Scheme facts are never overridden.** Scheme questions retrieve only that scheme's own "
      "pages; general educational pages answer only general questions "
      "(`rag/planner.py`).")
    a("* **Deployment.** The 28 Phase 11 pages are added to the hosted volume by the versioned "
      f"migration [`deploy/corpus/corpus_v2.json`]({REPO}deploy/corpus/corpus_v2.json) "
      "(`jobs/corpus_migrate.py`): the container fetches each page itself and stores it only if "
      "its content hash equals the pin listed there.")
    a("* **Redistribution.** AMFI's Mutual Funds Sahi Hai site states \"Copyright © AMFI, All "
      "Rights Reserved\"; no reuse licence was found for the official pages. Full-text copies of "
      "the Phase 11 pages are therefore **not** committed (the plan holds only URLs and hashes). "
      "The Phase 10 deployment seed (`deploy/seed/`) already contains sanitized snapshots of the "
      "original 10 pages; that pre-existing packaging is disclosed as an open operator decision "
      "in [submission.md](submission.md).")
    a("")
    a("Regenerate: `.venv\\Scripts\\python eval\\make_source_manifest.py`. Verify: "
      "`python -m groww_capstone.jobs.sources status` · `python -m groww_capstone.jobs.index "
      "verify` · `python -m groww_capstone.jobs.corpus_migrate status`.")
    args.out.write_text("\n".join(L) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"registered": len(registry.sources), "used": len(used),
                      "unused": len(unused), "chunks": len(index.chunks)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
