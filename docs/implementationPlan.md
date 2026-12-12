# Implementation Plan — Groww Agentic Capstone

| Field | Value |
|---|---|
| Last updated | 2026-12-12 (Phase 11) |
| Deadline | 2026-12-20 23:59 IST (updated; originally 2026-12-11) |

Each phase stops for review. No phase starts automatically.

| # | Phase | Status | Main outputs | Exit criteria |
|---|---|---|---|---|
| 1 | Audit | **Completed** 2026-12-06 | Phase 1 audit report (requirement IDs WF/IR/LC/PC/UI/EV/DP) | Reuse map, blockers, stack decision reviewed |
| 2 | Architecture and secure foundation | **Completed** (accepted) | Docs; config; errors; safe logging; privacy service + 7 guards; models; SQLite schema v1 + migrations + repositories; historical CSV ingestion; source registry (unconfigured); Streamlit health page | All offline tests pass; PII canary passes; historical CSV imported with a safe summary; secret scan clean; reference repos unchanged |
| 3 | Official source corpus and Agentic RAG | **Completed** (accepted as foundation; reconstructed corpus) | Registry populated with a reconstructed official corpus (assignment URLs still unavailable); snapshot fetcher (allowlist + redirect checks); chunking; FastEmbed + BM25 + NumPy index; retrieval planner, grader, bounded retry subgraph | Registry contains exactly the assignment sources, each `verified` with snapshot hash; retrieval traces show plan → grade → retry ≤ N; fallback names documents tried |
| 4 | Multi-agent investor response loop | **Completed** (accepted; offline; live LLM pending) | Leased question queue (schema v3); orchestrator; Agentic RAG agent; independent compliance reviewer; three-agent LangGraph with typed state (no checkpointer: lease recovery instead); persisted drafts + reviewer results; CLI; minimal Streamlit queue page; bounded PDF extraction (KIMs registered, not ingested: robots 403); review-ID remediation | Every synthetic question yields a draft, refusal, privacy rejection, or fallback; refusal set 100%; reply validators enforce ≤ 3 sentences and 1 citation |
| 5 | Weekly review feedback loop | **Completed** (accepted with documented limitations) | Schema v4; review selection (IST, historical/live, stale, dedupe); Theme Clustering / Weekly Pulse / Canonical Explainer agents in a bounded weekly LangGraph; independent weekly reviewer; run lifecycle (identity, idempotency, reruns, recovery); pending explainers + lookup contract; approval previews; CLI; minimal Streamlit weekly page | Real W35 and W38 pulses valid and pending approval; explainers honestly blocked; 544 offline tests pass |
| 6 | Bidirectional loop integration | **Completed** (accepted as foundation, with documented limitations) | Schema v5; semantic question grouping (partition + synonyms + qualifiers + BGE, τ 0.85 calibrated); `analyse_questions` weekly node, pulse section with actual counts, reviewer re-validation, run identity incl. question dataset; explainer origin + multi-topic attempts; validated canonical reuse before retrieval (approval binding + hash + sources + claims + applicability); reuse log; CLIs; isolated demonstration; Streamlit sections | 4/5/6 threshold demonstrated; zero fresh retrieval on accepted reuse; 14/14 invalid reuse refused; 604 offline tests pass |
| 7 | Human approval and MCP integration | **Completed** (accepted for implemented, offline-tested functionality; live Groq/MCP unverified) | Schema v6; operator auth (PBKDF2 + server-side sessions); approval service (preview/approve/edit/reject/withdraw, revision binding, edit revalidation); production canonical publication; separate Docs/Gmail authorization bound to payload hash + manifest; MCP client (streamable HTTP); execution gateway + `external_executions` ledger (dry-run, unknown outcome, reconciliation); Approval Center page; approvals CLI; isolated demonstration | Edit invalidates approval; one approval never authorizes another action; duplicate execution refused; fake-MCP tests pass; live call only with explicit go-ahead; 710 offline tests pass |
| 8 | Professional dashboard, UX and interface validation | **Completed — awaiting review** (offline; dry-run delivery; live Groq/MCP unverified) | "Groww Support Intelligence" shell with `st.navigation`; 8 pages in `app/views/`; `ui` read models + components; theme config; isolated demo DB job (`jobs.ui_demo`); AppTest click-through tests; walkthrough evaluation (`eval/run_ui_walkthrough.py`); UI, demo and testing docs | Every page loads; approve/reject/edit/authorize/dry-run clicked through AppTest; walkthrough first run recorded; regression suite green; no schema change |
| 9 | Scheduling and assembled-system evaluations | Completed — awaiting review | External weekly trigger; eval runner; grounding (≥ 15 claims), compliance, privacy, edit-correctness evals | One recorded scheduled run reaching `awaiting_approval`; eval results from real runs |
| 10 | Deployment and submission | **Completed** 2026-12-11 (accepted with documented limitations) (hosted-verified; see `docs/phase10-deployment.md`; DP-01 Partial: no scheduled run yet) | Railway services, persistent storage, auth, README, evidence | URL works; data survives redeploy; submission package complete |
| 11 | Final assignment requirements | **In progress** 2026-12-12 | 30+ verified official sources (38/44, 184 chunks), `docs/SOURCE_MANIFEST.md`, `docs/EVALS_REPORT.md` (Golden Dataset + Adversarial Tests), routing fixes, scheduler readiness from evidence, non-destructive corpus migration, 5-minute demo script, submission package | Deliverables 1, 2, 4, 5 ready; video recorded by the operator; hosted corpus shows 184 chunks; Dec 14 scheduled-run check recorded |

## Open blockers

1. **Five assignment-provided HDFC scheme URLs unavailable.** The corpus is a reconstructed official
   corpus (`reconstructed_replacement`); IR-05 stays partial until the exact match is confirmed.
2. **Scheme TER values.** The HDFC pages state TER without a unit → TER questions fall back. The five
   KIM PDFs linked from those pages state audited Direct/Regular expenses in % p.a. for FY ended
   31 Mar 2026 and are registered with provenance, but `files.hdfcfund.com/robots.txt` answers 403 and
   the fetcher treats that as disallow-all, so they are **not ingested**. Decision (Phase 5 brief):
   keep the conservative policy; no bypass; no scheme TER inferred from unitless numbers.
3. **Responsiveness** is rule-based. The Phase 4 KYC-documents fallback (f08) was fixed in Phase 5 in
   the drafter (facet preference); the reviewer is unchanged. f08 is a known item, not unseen.
4. **Live Groq validation pending** (no key; `jobs.live_llm_smoke --confirm-live` prepared and, in
   Phase 7, reports provider calls, accepted structured outputs, error codes and fallback use).
5. Review dataset is historical (2026-07-24 → 2026-09-19, 73 rows). Live mode needs a recent CSV;
   without one a live run ends `insufficient_data` (verified on the runtime DB).
6. **Live MCP unverified**: needs your MCP endpoint, bearer token, test Google Doc ID and draft
   recipient (see `docs/live-integration-setup.md`) and explicit authorization. The server has no
   idempotency key, so delivery cannot be exactly-once (documented).
7. **Explainers on real weeks are blocked**: the recurring confusions (trading withdrawals, equity
   charges) have no registered official source. Phase 6 investigation: `https://groww.in/pricing`
   is an official, robots-allowed, server-rendered brokerage/charges page, but `groww.in` is not an
   approved host → **reported for approval, not registered**. No readable official Groww page on
   withdrawal processing was found (help-centre article bodies are client-side rendered).
8. **Production canonical reuse** is wired to the Phase 7 approval service and needs one real
   operator approval (none recorded yet; `OPERATOR_ACCOUNTS` not configured). Test-operator and
   fixture approvals are refused in production.
9. **No genuine investor questions** exist in the runtime DB; recurring-question counts so far are
   synthetic demonstration counts (labelled).

## Cut list if time runs short

Graph visualisation, Anthropic fallback provider, UI polish, PostgreSQL implementation (keep SQLite on
a volume).
