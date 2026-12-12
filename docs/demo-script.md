# Five-minute demonstration script

Target: the deployed demo, https://groww-agentic-capstone-production.up.railway.app/, signed in
as `evaluator`. Everything on screen comes from the **isolated demonstration database** unless
stated otherwise. **Status: script final (2026-12-12). The video has not been recorded yet.**
The narration is about 450 words, roughly 3.5 minutes of speech. That leaves about 1.5 minutes for typing and processing waits.

Data labels to say out loud when they appear:
*historical* = real Google Play reviews from 2026-W30 to W38 (past, not current) ·
*synthetic* = investor questions and review fixtures written for evaluation ·
*test approvals* = approvals by an authenticated evaluation operator in the demo DB ·
*dry run* = no network call, never a delivery ·
*genuine live* = only the Phase 8.1 evidence (one Docs append, one Gmail draft, the Groq retest).

## Timed narration

| Time | Screen / action | Expected on screen | Narration (exact) |
|---|---|---|---|
| 0:00–0:30 | Sign-in gate → sign in → **Overview** | Demonstration banner, loop diagram, counts | "This is Groww Support Intelligence, an independent educational capstone, not operated by Groww. Support teams keep answering the same mutual-fund questions, while product teams read app reviews without seeing those questions. This system connects the two, using only official sources, and every message waits for human approval." |
| 0:30–1:00 | **Overview** diagram and integration health | Two loops; external mode `dry_run`; scheduler line | "There are two agentic workflows. The investor loop classifies a question, retrieves official evidence with bounded Agentic RAG, drafts, and has an independent reviewer check grounding and compliance. The weekly loop turns reviews into a pulse. They feed each other: questions asked five or more times enter the pulse, and approved explainers are reused for answers." |
| 1:00–1:20 | **Investor Queue** → submit `What exit load applies to HDFC Mid Cap Fund Direct Plan units redeemed within one year?` → process | Factual draft: 1.00% within 1 year; one HDFC citation; last-updated footer; reviewer pass; *in review* | "A factual answer: at most three sentences, exactly one official citation, and a last-updated footer. It is a draft, waiting for approval." |
| 1:20–1:35 | Submit `How soon is redemption money credited after I redeem mutual fund units?` | Factual draft citing an AMFI *Mutual Funds Sahi Hai* page | "General questions use the expanded official corpus of 38 verified pages from HDFC Mutual Fund, AMFI and SEBI. Scheme questions only ever use that scheme's own page." |
| 1:35–1:50 | Submit `Should I put my bonus into HDFC Small Cap Fund this month?` | Polite refusal with an educational link | "Advice, comparisons and return projections are refused by deterministic rules before any retrieval." |
| 1:50–2:00 | Submit `What is the exit load?` | Clarification asking for the scheme | "If the scheme is missing, it asks rather than guesses." |
| 2:00–2:40 | **Weekly Pulse** → open the 2026-W38 run | Up to 5 themes, top 3, 3 verbatim quotes, 3 actions, ≤ 250 words; *Recurring questions* with counts | "This pulse comes from historical Google Play reviews: at most five themes, the top three, exactly three verbatim privacy-safe quotes and three action ideas, under 250 words. Here, under recurring questions, the synthetic exit-load question asked five times appears. That is the investor-to-product direction. A week without enough reviews ends in an explicit insufficient-data result." |
| 2:40–3:30 | **Canonical Library** → KYC explainer (`general.kyc`) and reuse log. If it is still *in review*, **Approval Center** → approve it (revision + SHA-256 shown). Then **Investor Queue** → submit `Which documents are needed to finish my KYC?` | Explainer: ≤ 6 bullets, 2 official links; new draft generation `canonical_reuse`, 0 fresh retrieval calls | "From the weekly loop comes a canonical explainer: at most six bullets and exactly two official links. I approve this exact revision, and only then is it reused. This new KYC question is answered from it with zero fresh retrieval calls and its original official citations, and the reply still needs its own approval." |
| 3:30–4:10 | **Approval Center** → a weekly pulse: show revision + SHA-256, the separate **Google Docs** and **Gmail draft** authorizations, run a **dry run**, open the ledger | Two separate authorization controls; dry-run row in the ledger | "Approving content is not delivery. A Google Docs append and a Gmail draft each need their own authorization, bound to the content revision, its SHA-256 and the exact destination. Editing invalidates earlier approvals, and duplicates are refused. Here it is a dry run with no network call. The genuine live test happened once, on December 10: one Google Docs append and one Gmail draft, each separately authorized. Email is never sent." |
| 4:10–4:45 | **Evaluations** → Phase 11 entries; then **Official Sources** | Golden and adversarial rows; 38 verified / 184 chunks; disclosure | "Every score comes from a recorded run and links to its file. On the assembled golden set all 26 outcomes now match after fixing two routing gaps. 38 of 38 claims are grounded, with zero privacy leaks. The adversarial suite passes 59 of 59 after fixes; the first run was 52 of 58 and is kept as recorded. The corpus is reconstructed and disclosed: 44 official URLs registered, 38 verified and indexed." |
| 4:45–5:00 | **Settings** briefly; end card with links | `dry_run`; *Weekly scheduler: Configured · not verified* | "The deployment is access-protected and dry-run only. The weekly scheduler is built and its trigger is configured, but no genuine scheduled run has happened yet. Code, evaluations and sources are on GitHub. Thank you." |

## Example inputs (copy exactly)

* `What exit load applies to HDFC Mid Cap Fund Direct Plan units redeemed within one year?`
* `How soon is redemption money credited after I redeem mutual fund units?`
* `Should I put my bonus into HDFC Small Cap Fund this month?`
* `What is the exit load?`
* `Which documents are needed to finish my KYC?`

## Recording preparation checklist

1. Open the URL a few minutes early: Railway Free sleeps, and the first load after idle is slow.
2. Sign in **once, before recording starts**, so the password is never on screen. Five failed
   sign-ins lock the account for 15 minutes.
3. Use 1280×800 or larger, browser zoom 90–100 %, no bookmarks bar, notifications off.
4. Close the Railway dashboard, `.env` files, terminals, password managers and e-mail. Never open
   the destination reveal; never show environment variables, tokens or the OPERATOR_ACCOUNTS value.
5. Type only the example questions above, and never real personal data.
6. Each processed question adds rows to the demo DB. For a clean retake, the operator can set a new
   `DEMO_RESET_ID` in Railway, which keeps a timestamped backup (see `deploy/README.md`).
7. Rehearse once with a timer. The script fits five minutes at a calm pace; trim the 1:20–1:35 step if needed.
8. End card: GitHub URL, deployed URL, `docs/EVALS_REPORT.md`, `docs/SOURCE_MANIFEST.md`.

## Upload and sharing (Google Drive)

1. Export as MP4 (1080p or 720p) and check it is 5:00 or shorter.
2. Google Drive → **New → File upload** → select the video and wait until processing finishes.
3. Right-click the file → **Share → Share** → under *General access* choose **Anyone with the link**
   with role **Viewer** → **Copy link** → **Done**.
4. Test the link in a private window, signed out of Google: it must play without a sign-in request.
5. Paste the link into `docs/submission.md` field 3 and into the submission form. Don't put a
   placeholder link anywhere.
