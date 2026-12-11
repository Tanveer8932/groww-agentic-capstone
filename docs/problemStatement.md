# Problem Statement — Groww Agentic Capstone

| Field | Value |
|---|---|
| Status | v1 (Phase 2) |
| Last updated | 2026-12-06 |
| Deadline | 2026-12-11 23:59 IST |
| Related | [architecture.md](architecture.md), [requirements-matrix.md](requirements-matrix.md), [implementationPlan.md](implementationPlan.md) |

## 1. Business problem

Groww serves a large population of retail mutual fund investors. Two streams of customer signal arrive
continuously and are handled by different teams:

- **Investor questions** (support): "What is the exit load of scheme X?", "What is the expense ratio?",
  "How do I download my capital gains statement?". Answers must be factual, sourced from official
  documents, compliant with mutual fund communication rules, and free of investment advice.
- **App reviews** (product): public Google Play reviews describing failures, confusion, and requests.

Today these streams do not inform each other. Support re-answers the same confusing question many
times without the product team learning that a screen or fee disclosure is unclear. Product writes
weekly summaries without knowing which questions support keeps receiving, and support has no reusable,
approved explanation to send when a theme recurs.

## 2. The support / product feedback disconnect

| Symptom | Consequence |
|---|---|
| The same question is answered repeatedly, each time from scratch | Inconsistent answers, wasted effort, compliance risk |
| Weekly review summaries ignore support volume | Product prioritises without the strongest signal of confusion |
| Explanations written for one investor are not reused | No canonical, approved wording; repeated review effort |
| LLM drafting without controls | Invented numbers, unsupported claims, uncited answers, accidental advice |
| Free-text channels contain PAN, Aadhaar, OTPs, phone numbers | Privacy leakage into databases, logs, prompts, and external tools |

## 3. Target users

| User | Need |
|---|---|
| Support agent / investor-relations reviewer | Grounded, compliant reply drafts they can approve, edit, or reject one at a time |
| Product manager | A trustworthy weekly pulse in Google Docs plus a Gmail draft, including repeated investor questions |
| Compliance reviewer | Proof that replies cite official sources only, contain no advice, and leak no PII |
| Operator | A scheduled weekly run that stops at the approval gate; clear errors; no surprise external writes |

## 4. Weekly feedback loop

1. Import privacy-sanitized reviews for an explicit review period (historical as-of week, or a recent
   live CSV).
2. Check that the period has enough reviews; otherwise report "insufficient data" honestly.
3. Group reviews into at most 5 themes, rank them, select the top 3.
4. Select exactly 3 verbatim quotes from quote-eligible (never-redacted) reviews.
5. Propose exactly 3 action ideas tied to themes.
6. Add questions asked ≥ 5 times that week (from the investor loop).
7. Validate (≤ 250 words, counts, quotes verbatim, no PII) and stop at the human approval gate.
8. After separate approvals, append to Google Docs and create a Gmail **draft** through MCP.

## 5. Investor response loop

1. Receive a question; sanitize it at the boundary (redact or reject).
2. Classify intent; route advice, recommendation, comparison, and return-calculation requests to a
   polite compliant refusal with an educational official link.
3. For factual questions: reuse an approved canonical explainer when applicable; otherwise plan
   retrieval, select official sources, retrieve, grade evidence sufficiency, and retry a bounded
   number of times.
4. Draft ≤ 3 sentences with exactly 1 official citation and a last-updated footer.
5. Independent reviewer checks grounding, compliance, citation, and privacy.
6. If evidence is insufficient, produce a polite fallback that names the documents searched.
7. Human approves, edits, or rejects each draft independently.

## 6. Bidirectional connection

- **Direction 1 (investor → feedback):** semantically equivalent questions are grouped per IST week;
  groups with ≥ 5 members appear in that week's pulse.
- **Direction 2 (feedback → investor):** the weekly loop produces canonical explainers (≤ 6 bullets,
  exactly 2 official links); once approved, the investor loop prefers them and cites their original
  official sources.

## 7. Objectives

1. Grounded, compliant, cited investor reply drafts — or honest fallbacks.
2. A weekly, evidence-traceable product pulse.
3. A measurable link between the two loops in both directions.
4. Privacy enforced at every boundary.
5. Human approval bound to exact content and exact destination for every external action.
6. A deployed system with durable storage and an external weekly schedule.

## 8. Non-goals

- Sending email (only Gmail drafts are created).
- Investment advice, recommendations, scheme comparisons, or return projections.
- Using non-official sources (blogs, aggregators, forums) for facts.
- Scraping the Play Store or bypassing rate limits or authentication.
- Real-time monitoring; translation of non-English reviews; Apple App Store reviews.
- Autonomous external actions without human approval.

## 9. Functional requirements (summary — IDs in requirements-matrix.md)

| Area | Requirement IDs |
|---|---|
| Weekly feedback | WF-01 … WF-11 |
| Investor response | IR-01 … IR-09 |
| Loop connection | LC-01 … LC-04 |
| Privacy and compliance | PC-01 … PC-07 |
| User interface | UI-01 … UI-07 |
| Evaluation | EV-01 … EV-04 |
| Deployment | DP-01 |

## 10. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-01 | Runs offline for tests; no credentials needed except for live phases |
| NFR-02 | All LLM loops bounded; graph recursion limits set |
| NFR-03 | UTC storage; Asia/Kolkata reporting and week boundaries |
| NFR-04 | Logs contain only allowlisted metadata; no content, prompts, outputs, or secrets |
| NFR-05 | Idempotent external execution (unique execution IDs) |
| NFR-06 | SQLite locally; repository interfaces allow PostgreSQL in production |
| NFR-07 | Reproducible environment (pinned versions in phase extras) |

## 11. Constraints

- Five working days to the deadline.
- **The five assignment-provided HDFC scheme URLs are unavailable.** No real financial grounding is
  possible until they are supplied. No substitutes are presented as the assignment corpus.
- The only review dataset is 73 historical reviews dated 2026-07-24 to 2026-09-19. It may be used only
  as a labelled historical dataset.
- Groq free-tier rate limits.
- MCP destinations and credentials arrive in a later phase.

## 12. Success criteria

- Every test question receives a compliant draft, refusal, or honest fallback (no fabricated facts).
- Every factual reply has exactly 1 approved official citation and ≤ 3 sentences.
- The pulse satisfies the structural constraints, or is explicitly marked insufficient.
- Both loop-connection integration tests pass.
- The PII canary suite finds zero leaks across DB, logs, state, prompts, and payloads.
- No external action executes without a valid, revision-bound authorization; duplicates are refused.
- Evaluation numbers come from recorded runs only.
