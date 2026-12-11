# Demonstration script (5–7 minutes)

Target: the deployed demo (or a local run with `DATABASE_URL` pointing at a copy of
`deploy/seed/demo/phase9_demo.db`). Sign in as `evaluator`. Everything shown is from the
**isolated demonstration database** unless stated otherwise.

Data labels to say out loud:
*historical* = real Google Play reviews from 2026-W30…W38 (past, not current) ·
*synthetic* = investor questions and review fixtures written for evaluation ·
*test approvals* = approvals by an authenticated evaluation operator in the demo DB ·
*dry run* = no network call, never a delivery ·
*genuine live* = only the Phase 8.1 evidence files (one Docs append, one Gmail draft, Groq retest).

| Time | Page | Action | Say |
|---|---|---|---|
| 0:00–0:30 | Sign-in gate | Open the URL; show the gate; sign in | "The whole app is access-protected with the operator accounts from the approval system. Independent educational prototype, not operated or endorsed by Groww." |
| 0:30–1:15 | **Overview** | Point at the demonstration banner, the loop diagram, counts, integration health, scheduler status | "Two loops connected both ways. External mode is dry_run. MCP shows *Live verified* only from ledger rows — this demo DB has none, so it doesn't claim it here; the genuine live evidence is on Evaluations." |
| 1:15–2:30 | **Investor Queue** | Submit: `What is the exit load of HDFC Mid Cap Fund Direct Plan?` → process | "Factual: ≤ 3 sentences, exactly one official citation, last-updated footer, independent reviewer pass, now awaiting human approval." |
| | | Submit: `Should I put my bonus into HDFC Small Cap Fund this month?` | "Investment advice → polite refusal with an educational link." |
| | | Submit: `What is the exit load?` | "No scheme → clarification." |
| | | Submit: `Is there a lock-in on HDFC Small Cap Fund Direct Plan?` | "Not in the official corpus → insufficient-evidence fallback naming the documents searched; no fact invented." |
| 2:30–3:30 | **Weekly Pulse** | Open the 2026-W38 connected run | "Historical reviews: ≤ 5 themes, top 3, exactly 3 verbatim quotes, 3 action ideas, ≤ 250 words. *Recurring questions*: the exit-load question asked 5+ times (synthetic) appears with its count — direction A. W37 had 9 reviews → explicit insufficient_data." |
| 3:30–4:15 | **Canonical Library** | Show the approved KYC explainer and the reuse log | "≤ 6 bullets, exactly 2 official links. The reuse log shows an answer with 0 fresh retrieval calls — direction B." |
| 4:15–5:30 | **Approval Center** | Pick the *in_review* `Canonical explainer general.kyc`; approve (revision + SHA-256 shown). Then on Investor Queue submit `Which documents are needed to finish my KYC?` | "A real operator approval in production mode. The new KYC question is answered by canonical reuse — reason `approved_current_applicable`, 0 fresh retrievals — and the reply still needs its own approval." (Verified in the container before submission.) |
| | | Open a weekly pulse: show **Google Docs** and **Gmail draft** authorization as two separate controls; run a **dry run**; open the execution ledger | "Content approval is not delivery. Each action has its own authorization bound to the payload hash and destination fingerprint. Dry runs make no network call. Gmail is draft-only; sending is never allowed." |
| 5:30–6:30 | **Evaluations** | Phase 9 results, claims table, privacy scans; Phase 8.1 live rows | "26/26 questions accounted for, 24/26 routed as expected — two safe mis-routes we report, not hide. 38/38 claim checks grounded (37 unique). 0 privacy leaks over 17 fictional variants. Genuine live: one Google Docs append and one Gmail draft on 2026-12-10, each separately authorized; Groq retest 14/17 structured outputs, 0 provider errors." |
| 6:30–7:00 | **Official Sources**, **Settings** | Registry and reconstructed-corpus disclosure; settings (dry_run, access mode, scheduler) | "Reconstructed official corpus, robots respected, KIM PDFs blocked and disclosed. Weekly tick runs hourly in the container; slot Monday 09:00 IST; no live reviews here, so scheduled runs end in insufficient_data. No scheduled weekly slot has fired before the deadline." |

Notes for the recorder:

* Each processed question adds rows to the demo DB; reset with `DEMO_RESET_ID` (see
  `deploy/README.md`) if a clean take is needed.
* Never type real personal data. To show privacy redaction, use obviously fictional values only.
* Do not open the destination reveal; destinations in the demo are fictional placeholders.
