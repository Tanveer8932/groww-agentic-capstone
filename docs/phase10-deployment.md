# Phase 10 — Deployment verification record

| Field | Value |
|---|---|
| Date | 2026-12-11 |
| Architecture | One Railway service from `Dockerfile`: Streamlit + supercronic (weekly tick) in one container, one volume at `/data` ([deploy/README.md](../deploy/README.md)) |
| Data | Isolated Phase 9 demonstration DB (`deploy/seed/`), schema v7 — historical reviews (historical), synthetic questions and review fixtures, test approvals, dry-run executions |
| External actions | `EXTERNAL_ACTION_MODE=dry_run`; no MCP endpoint/token, no Groq key in the deployment |

## 1. Local container verification (same image, Docker Desktop, `--memory 512m`)

| Check | Result |
|---|---|
| Build | `docker build` succeeded; image 1.22 GB; supercronic v0.2.51 sha256-verified |
| First start | Seed copied (`deploy.seed`), `init_db` → schema v7, health `/_stcore/health` → 200 |
| Memory | idle ~53–66 MiB; peak 329 MB (`memory.peak`) while answering an investor question with FastEmbed + LangGraph |
| Investor pipeline in container | exit-load question → `factual` draft (throwaway DB copy) |
| Access gate (in-container AppTest, `deploy/smoke_pages.py`) | gate shown before sign-in, 0 metrics rendered; wrong password refused; sign-in succeeded |
| Eight pages (signed in) | Overview, Investor Queue, Weekly Pulse, Canonical Library, Approval Center, Official Sources, Evaluations, Settings — **0 exceptions, 0 errors** each; expected warnings only (demo banner, internal-note label, W37-style `insufficient_quotes` pulse, unconfigured Docs/Gmail destinations) |
| Page markers | Overview demonstration banner; Approval Center "Signed in as" + ledger; Official Sources reconstructed-corpus disclosure; Evaluations Phase 9 + claims; Settings `dry_run` |
| Scheduler process | supercronic running with `deploy/scheduler/crontab` |
| Controlled manual tick (due slot W49) | `duplicate_finished` (slot already finished by the Phase 9 evaluation) |
| Controlled manual tick (`--week 2026-W48`) | `claimed` → `insufficient_data` / `no_live_data`, `external_actions_executed=0`; repeat → `duplicate_finished` |
| Approvals / executions after ticks | unchanged (13 approval records; 1 dry-run execution) |
| Restart | `docker restart`: seed **not** re-copied, W48 row persisted, `integrity_check` ok, schema v7 |
| Canonical reuse in production mode (throwaway copy) | operator approval of the in-review KYC explainer → next KYC question answered by `canonical_reuse`, `approved_current_applicable`, **0 fresh retrievals**, reviewer pass |

These are **manual/controlled** triggers (`trigger_source='manual'`), not scheduled executions.
No genuine scheduled weekly slot occurs before the submission deadline (next slot Monday
2026-12-14 09:00 IST).

## 2. Deployed service (Railway)

Recorded only after verification against the real URL. Status at the time of writing: **pending
operator setup** (Railway dashboard: service from GitHub, volume `/data`, variables). See §3.

## 3. Results of deployed verification

_Not yet performed._
