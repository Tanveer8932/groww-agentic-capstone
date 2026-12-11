# Submission package — Groww Agentic Capstone

> The original assignment submission instructions are **not available in this repository**; this
> package follows the deliverables listed in the Phase 10 brief and
> [problemStatement.md](problemStatement.md). Check the submission form for any extra fields.

## 1. Links

| Item | Value |
|---|---|
| GitHub repository | https://github.com/Tanveer8932/groww-agentic-capstone |
| Deployed application | Recorded in [phase10-deployment.md](phase10-deployment.md) §2 once verified (sign-in required; `evaluator` credentials shared privately in the form) |
| Demo script | [demo-script.md](demo-script.md) |

## 2. Short project description (paste into the form)

> **Groww Support Intelligence** is an independent educational capstone (not affiliated with
> Groww): a privacy-first, human-approved multi-agent system built with LangGraph, Streamlit,
> FastEmbed + BM25 hybrid Agentic RAG and an existing Google Workspace MCP server. An investor
> response loop answers mutual-fund questions only from registered official sources (≤ 3
> sentences, exactly one citation, refusals for advice, clarifications, honest fallbacks) with an
> independent compliance reviewer. A weekly feedback loop turns Google Play reviews into a ≤ 250
> word pulse (themes, 3 verbatim quotes, 3 actions). The loops are bidirectional: questions asked
> 5+ times a week enter the pulse, and approved canonical explainers are reused by the investor
> loop with zero fresh retrieval. Every reply, pulse and explainer needs human approval, and each
> Google Docs append or Gmail draft needs its own authorization. Evaluation: 26/26 synthetic
> investor questions accounted for (24/26 routed as expected), 38/38 claim checks grounded, 0
> privacy leaks over 17 fictional variants, 836 offline tests; one genuine live Docs append and
> one Gmail draft were verified. Deployed on Railway with an access-protected, dry-run
> demonstration and a weekly scheduler.

## 3. Architecture and workflows

[README §2–9](../README.md) (diagram, both loops, agents, RAG, compliance, approval, MCP,
scheduler) · [architecture.md](architecture.md) · [bidirectional-integration.md](bidirectional-integration.md).

## 4. Setup and usage

[README §11–12](../README.md) · [deploy/README.md](../deploy/README.md) · commands in [CLAUDE.md §7](../CLAUDE.md).

## 5–11. Evidence map

| # | Evidence | Kind | Where |
|---|---|---|---|
| 5 | Evaluation summary | Deterministic evaluation on an isolated DB | [phase9-evaluation.md](phase9-evaluation.md), `eval/results/phase9_evaluation_v1.json` |
| 6 | Claim grounding: 38/38 checks (37 unique claims), source span / review IDs per claim | Deterministic evaluation | same, claims section; dashboard **Evaluations** |
| 7 | Privacy and compliance: 0 leaks / 17 fictional variants / 8 categories; refusals, clarifications, fallbacks; 2 safe routing limitations | Deterministic evaluation | same; [compliance-reviewer.md](compliance-reviewer.md) |
| 8 | Human approval: revision + SHA-256 binding, edit invalidation, separate Docs/Gmail authorizations, ledger | Automated tests + test approvals + dry runs | [human-approval.md](human-approval.md), [approval-evaluation.md](approval-evaluation.md), `eval/results/phase7_approval_demo_v1.json`; live demo step in [demo-script.md](demo-script.md) |
| 9 | Bidirectional integration: A (4 → 5 → 6 count, enters pulse at 5), B (reuse with 0 fresh retrievals) | Synthetic demonstration | [phase9-evaluation.md §3](phase9-evaluation.md), `eval/results/phase6_bidirectional_demo_v1.json` |
| 10 | Live MCP: 1 Google Docs append (1621 chars) + 1 Gmail draft (never sent), 2026-12-10, per-action operator authorization; 3 earlier failed Docs attempts disclosed | **Genuine live integration** | `eval/results/phase8_1_live_mcp_v1.json`, [live-integration-setup.md §3b](live-integration-setup.md) |
| 10b | Live Groq retest: 17 requests, 14 structured outputs accepted, 0 provider errors | **Genuine live integration** | `eval/results/phase8_1_live_llm_smoke_retest_v1.json` |
| 11 | Scheduling: idempotent tick, 22 scheduler tests, container cron, controlled manual ticks (claim, duplicate refusal, insufficient data, restart persistence) | Automated tests + controlled manual trigger (**not** a scheduled run) | [scheduling.md](scheduling.md), [phase10-deployment.md](phase10-deployment.md) |
| — | Requirements coverage | — | [requirements-matrix.md](requirements-matrix.md) |

## 12. Known limitations

See [README §14](../README.md#14-known-limitations).

## Recording (if a video is required)

Record the [demo-script.md](demo-script.md) sequence (5–7 min) on the deployed URL, signed in as
`evaluator`, at 1280×800 or larger. Do not show the password or any environment variables. Reset
the demo first if needed (`DEMO_RESET_ID`).
