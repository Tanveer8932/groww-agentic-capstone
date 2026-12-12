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

| Field | Value |
|---|---|
| URL | https://groww-agentic-capstone-production.up.railway.app/ |
| Repository / commit deployed | https://github.com/Tanveer8932/groww-agentic-capstone (`main`) |
| Plan | Railway Free (see limitations in §4) |
| Access | Whole-app sign-in (`APP_ACCESS_MODE=operator`); evaluator account `evaluator`, password shared privately |

### 2a. Operator-confirmed setup (Railway dashboard and deploy logs, reported by the operator)

Not independently observable from outside the container; recorded as the operator's confirmation.

* Service Online; persistent volume mounted at `/data`.
* `init_db` → SQLite schema v7; demonstration database seeded (first start).
* Streamlit listening on `0.0.0.0:8080` (Railway-injected `PORT=8080`).
* Public application loads; application-wide sign-in screen renders; evaluator sign-in succeeds.

### 2b. Port mismatch: diagnosis and correction

| | |
|---|---|
| Symptom | Service Online and deploy log healthy, but the public domain returned Railway's "Application failed to respond" page |
| Diagnosis | The public domain's **target port was 8501** (the Dockerfile's `EXPOSE 8501` / the entrypoint's fallback default), while Railway injected **`PORT=8080`**. The entrypoint runs `streamlit --server.port=$PORT`, so Streamlit listened on 8080 and nothing answered on 8501. |
| Correction | Railway → Service → Settings → Networking → domain target port changed to **8080**. No code, image, variable or volume change; the database was not reset. |
| Result | Public URL and health endpoint respond over HTTPS (§3). |
| Guidance added | [deploy/README.md](../deploy/README.md) step 5 + troubleshooting: the target port must equal the injected `PORT` shown in the deploy log. |

## 3. Results of deployed verification (2026-12-11, from this workstation)

### 3a. HTTPS and health (curl)

| Check | Result |
|---|---|
| `GET https://…/` | 200 `text/html` (Streamlit shell), TLS verification ok (`ssl_verify_result=0`) |
| `GET https://…/_stcore/health` | 200 `ok` |
| `GET http://…/` | 301 → `https://…/` |

### 3b. Authenticated eight-page smoke (headless Edge via the Chrome DevTools Protocol)

Read-only: nothing was submitted, approved, authorized or executed. The evaluator password was read
from the local secrets file, typed into the form and never printed or stored; every page's text was
checked for it (`password_leaked=false` everywhere). Evidence:
`eval/results/phase10_deployed_smoke_v1.json` (run 1, 15:16:53–15:18:01Z).

| Check | Result |
|---|---|
| Gate before sign-in | Shown; 0 metrics, 0 navigation links rendered |
| Wrong password | Refused; gate stays, 0 metrics |
| Sign-in (`evaluator`) | Succeeded; 8 navigation links |
| Overview | 0 exceptions, 0 errors, 1 warning (demonstration banner), 15 metrics; `DEMONSTRATION` marker |
| Investor Queue | 0 exceptions, 0 errors, 2 warnings |
| Weekly Pulse | 0 exceptions, 0 errors, 2 warnings, 8 metrics |
| Canonical Library | 0 exceptions, 0 errors, 1 warning, 4 metrics |
| Approval Center | 0 exceptions, 0 errors, 1 warning; "Signed in as" + ledger markers |
| Official Sources | 0 exceptions, 0 errors, 1 warning, 4 metrics; reconstructed-corpus disclosure |
| Evaluations | 0 exceptions, 0 errors, 1 warning; Phase 9 results + claims |
| Settings | 0 exceptions, 0 errors, 1 warning; `dry_run` |
| Sign-out | Clicked (server-side session closed) |

Warnings are the expected labels (demonstration banner on every page; synthetic/insufficient-data
notes). **Incident during verification:** a second and third scripted run (intended only to capture
full page text) hit the login lockout (5 failures in 15 min, `operator_auth_events`): run 1's
deliberate wrong password, run 2's wrong password and its sign-in (run 2 stalled; its sign-in
outcome was not captured), and run 3's attempts (run 3 showed "Too many failed attempts"). The lockout behaved as designed. No further
attempt was made until the window expired; see §3c.

### 3c. Heading-verified re-run and deployed configuration (run 5, 15:56:53–15:57:58Z)

Evidence: `eval/results/phase10_deployed_smoke_v2.json`. Run 4 (15:55Z) signed in and rendered
4 pages with 0 exceptions, then the harness's sidebar clicks stopped navigating (page stayed on
Canonical Library); it was discarded and the harness changed to accept a page only when its `<h1>`
equals the page title. Run 5: one sign-in, no wrong-password attempt.

| Check | Result |
|---|---|
| Gate / sign-in | Gate shown (0 metrics); sign-in succeeded; signed out at the end |
| 8 pages, `<h1>` matches title | 8/8; **0 exceptions, 0 errors** on every page; warnings 1–2 (labels); `password_leaked=false` |
| Knowledge index (Settings readiness) | *Verified locally* — **85 chunks; manifest integrity verified on load** |
| Official sources | 16 registered, 10 verified, 6 stale or never checked, 85 indexed chunks; reconstructed-corpus disclosure and KIM robots-403 limitation shown |
| Database | SQLite **schema version 7**; demonstration DB; runtime data not in OneDrive |
| Evaluation evidence (Evaluations) | Phase 9 assembled-system evaluation (labelled synthetic / historical / dry run), 38-claim grounding section, privacy canaries, all Phase 3–9 result files listed; live MCP stated as ledger-only (Phase 8.1) |
| External execution | Mode **`dry_run`**; "no recorded live delivery"; Groq *Not configured*; MCP *Not configured* |
| Operator auth | 1 operator account configured; Approval Center shows "Signed in as operator:evaluator" |
| Scheduler (Overview) | `weekday=1 09:00 Asia/Kolkata` · **external trigger declared, not verified** · last scheduled slot 2026-W49 `insufficient_data` (`no_live_data`) **via evaluation** (the Phase 9 evaluation row in the seed, not a scheduled run) |

### 3d. What could not be verified from outside the container

* **supercronic is running / an hourly tick has fired on Railway.** No shell access to the Railway
  container was used, and a tick on an already-finished slot only records a refused duplicate
  trigger, which no page displays. Verified only in the local container (§1). The dashboard
  correctly reports the trigger as *declared, not verified*.
* **No genuine scheduled weekly run has occurred.** The next configured slot is Monday 2026-12-14
  09:00 IST, after the deadline. With no live Play Store reviews in the demo, a scheduled run would
  end in `insufficient_data`.
* **Volume persistence across a Railway redeploy/restart.** The volume mount at `/data` is the
  operator's confirmation; restart persistence was verified only locally (§1). The seeded data is
  identical on a fresh volume, so page counts alone cannot prove persistence.
* No investor question was submitted on the hosted app (read-only smoke). The investor pipeline in
  the same image was verified locally (§1).
* Memory usage on Railway was not measured (local peak 329 MB under a 512 MB cap).

### 3e. Known display inconsistency (not fixed; no code change at closure)

The Settings **Readiness** row "Weekly scheduler" still shows the Phase 8 label *Not implemented —
External scheduling is Phase 9; weekly runs are started manually*
(`ui/readmodels.py`, asserted by `tests/unit/test_phase8_readmodels.py`). It is out of date: the
scheduler tick exists (Phase 9) and the container cron is configured (Phase 10). The Overview line
and the Settings **Weekly scheduling** table show the accurate status (*declared, not verified*).

## 4. Limitations carried into submission

* **Railway Free:** 0.5 GB RAM / 1 vCPU, 0.5 GB volume, $1/month credit shared with the MCP
  service; the service **sleeps when idle**, so no cron trigger fires while asleep (catch-up of the
  latest due slot after wake). First request after sleep is slow.
* **Reconstructed official corpus** (IR-05 partial); snapshots from 2026-12-06, not refreshed in the
  deployment; HDFC KIM PDFs blocked by robots policy.
* **Demonstration data only:** historical reviews, synthetic questions/fixtures, test approvals,
  dry-run executions. No LLM or MCP secrets in the deployment.
* **Credential rotation outstanding:** the Google OAuth client/tokens and the MCP bearer token
  exposed during Phase 8.1 troubleshooting must be rotated by the operator before any further live
  use. Rotate the `evaluator` password after grading (new hash → `OPERATOR_ACCOUNTS`).
* Login lockout: 5 failed sign-ins in 15 minutes lock the account for the rest of the window
  (observed during this verification).

---

# Phase 11 — corpus migration, resources and pending acceptance checks

Submission deadline (updated): **2026-12-20 23:59 IST**. Phase 10 records above are historical and
unchanged.

## Phase 11 corpus migration (existing volume)

The entrypoint seeds only missing files, so a new image cannot update the corpus on the existing
`/data` volume. `deploy/entrypoint.sh` now runs `python -m groww_capstone.jobs.corpus_migrate apply`
after `init_db` and before supercronic/Streamlit (`timeout 240`, non-fatal). Plan:
`deploy/corpus/corpus_v2.json` (28 pinned official pages, **no source text**). Behaviour: integrity
check → base-corpus check → backups (`phase9_demo.db.pre-corpus-v2-phase11.bak`,
`index.pre-corpus-v2-phase11`) → fetch each pinned page (registry allowlist, robots.txt) and keep it
only if its content hash equals the pin → rebuild the index (staging → verify → swap) → the chunk
file must be byte-identical to the evaluated one → re-verify; on failure the previous index is
restored. Re-runs are no-ops (`already_applied`). Rollback: `corpus_migrate rollback` (restores the
pre-migration index and holds the plan until `apply --resume`; the DB backup is kept for a manual
restore and never applied automatically). History: `/data/corpus_migrations.json`.

## Local verification (2026-12-11, Docker Desktop, `--memory 512m`)

| Check | Result |
|---|---|
| Real upgrade path: Phase 10 image on a fresh volume, stopped; Phase 11 image on the same volume | `applied`: 28 pages fetched, all pins matched, index 85 → **184 chunks**, `index verify` ok |
| Time to healthy (first start, includes migration) | 129 s (Railway `healthcheckTimeout` raised to 300 s) |
| Peak memory sampled during migration + startup | **355 MiB** of 512 MiB (migration finishes before Streamlit starts) |
| Restart | `already_applied`, no fetch, no rebuild, healthy in 10 s |
| DB preservation (40-table fingerprint before/after) | 37 tables byte-identical; `source_revisions` / `source_fetch_attempts` append-only (30 → 58, 0 → 28); `sources` gained 28 rows and existing rows changed only `updated_at` (registry metadata sync); `integrity_check` ok; schema v7 |
| Volume usage after migration | index 620 KB, snapshots 876 KB, demo DB + backup 2.2 MB |
| Rollback / hold / resume / idempotent re-apply (scratch volume) | all as specified; 8 automated tests in `tests/integration/test_phase11_corpus_migration.py` |

Railway Free limits (0.5 GB RAM, 0.5 GB volume): fits with large margin.

## Phase 11 scheduled-run verification

Pending acceptance check for the next normal weekly slot: **Monday 2026-12-14 09:00 IST
(03:30 UTC)**. The container cron fires hourly at :15 and claims the most recent due slot once.
Railway Free sleeps when idle, so the trigger can only fire while the service is awake.

1. Any time after 2026-12-14 03:30 UTC, open the deployed URL once to wake the service (one sign-in).
2. Wait until at least the next :15 UTC past the hour (e.g. 04:15 UTC), then reload **Settings**.
3. Expected evidence: *Weekly scheduler* shows **genuine scheduled execution recorded:
   2026-W50 insufficient_data (no_live_data)** — the demonstration has no live reviews, so an
   explicit insufficient-data outcome (no pulse, no historical substitution) is the correct result.
   Only a `scheduler_runs` row with `trigger_source = 'scheduler'` counts; manual, test and
   evaluation runs never do.
4. Record: time checked (UTC), the Settings line verbatim, and the *Last scheduler-triggered run*
   row. If nothing is recorded after a :15 trigger while awake, record *not verified* with the time
   — do not create a manual tick as a substitute.
5. Railway deploy logs (operator) should show the tick's JSON line for the same time.

Until then the scheduler remains *implemented, trigger declared, not yet verified*.

**Status at submission (2026-12-12): the genuine scheduled weekly execution has not occurred.**
Submission does not wait for the 2026-12-14 slot. Evidence that does exist:
* implementation and idempotency tests (`tests/integration/test_phase9_scheduler.py`, part of the
  891-test suite);
* controlled ticks in the local container (§1);
* the hosted Settings row: *"1 evaluation/test fixture run(s) (not scheduled executions); no
  genuine scheduled execution recorded"* (`phase11_deployed_smoke_v5.json`).

None of these is a scheduled execution, and none is reported as one.

## Final closure hosted check (2026-12-12)

One read-only run with **one sign-in** at 12:27Z, about 7 minutes after the push of `aa3a511`.
Only three pages were checked, to avoid repeating the full smoke. Evidence:
`eval/results/phase11_deployed_final_v1.json`.

| Check | Result |
|---|---|
| `/_stcore/health` | 200 `ok` |
| Access gate | shown before sign-in, with 0 metrics and 0 navigation links; sign-in succeeded at the first attempt; password never in page text |
| Overview / Official Sources / Settings | h1 matches, 0 exceptions, 0 errors |
| Sources and index | Registered **44**, Verified **38**, Indexed chunks **184** ("manifest integrity verified on load") |
| Configuration | `Mode dry_run … no recorded live delivery`; SQLite schema version 7 |
| Scheduler row | "Configured · not verified — … 1 evaluation/test fixture run(s) (not scheduled executions); no genuine scheduled execution recorded" |
| Persistence marker | still present: Accepted questions **68**, Pending processing **1** |

From outside, it is not observable whether the `aa3a511` deployment was already Active at 12:27Z.
The operator confirms that in the Railway dashboard (see `docs/submission.md` → *Remaining
operator actions*).

## Evaluator access (Phase 11)

* The submission form has no credential field. Do **not** put the evaluator password in the
  repository, README, video or form text that is published. Recommended: send it through the
  course's private channel to the grader (LMS private message / instructor e-mail sent by the
  operator), or a one-time secret link (e.g. a self-destructing note) whose URL is shared privately.
* Operator ID `evaluator`; the password lives only in the operator's local secret store and as a
  PBKDF2 hash in Railway `OPERATOR_ACCOUNTS`. Rotate it after grading.
* Authentication is not removed. A public read-only mode was assessed and **not implemented**: it
  would need a separate code path that hides approval/execution controls and investor text; with
  private credential sharing it is unnecessary. The deployment cannot write externally in any case
  (`EXTERNAL_ACTION_MODE=dry_run`, no MCP/LLM secrets).
* Still required before any further live use: rotate the Google OAuth client/tokens and the MCP
  bearer token (checklist in `deploy/README.md`).

## Phase 11 hosted verification (2026-12-12, commit 7759a9c)

Read-only authenticated browser smoke (headless Edge via the DevTools protocol, operator
`evaluator`, **one sign-in per run**, password never printed or stored).

| Check | Result | Evidence |
|---|---|---|
| HTTPS + `/_stcore/health` | 200 `ok` | curl |
| Access gate before sign-in | shown; 0 metrics and 0 navigation links before sign-in | `eval/results/phase11_deployed_smoke_v1.json` |
| 8 pages (Overview, Investor Queue, Weekly Pulse, Canonical Library, Approval Center, Official Sources, Evaluations, Settings) | 8/8: h1 matches, 0 exceptions, 0 errors; password never in page text | same |
| Corpus migration on the existing Railway volume | applied: knowledge index **184 chunks** (manifest verified on load); Overview **Verified sources 38 / 44** (was 85 chunks, 10/16) | same |
| Existing data preserved | Overview counts after migration equal the pre-migration volume: 67 accepted questions, 97 historical reviews, 8 weekly runs, 65 drafts awaiting review, 1 approved explainer | same; DB fingerprint in the local Docker upgrade test |
| Configuration | schema v7, `dry_run`, no recorded live delivery, Groq/MCP not configured | same |
| Phase 11 evaluation evidence visible | Evaluations lists the Phase 11 entries | same |
| Persistence marker | one synthetic question submitted, not processed: Accepted 67 → **68**, Pending 0 → **1** | `eval/results/phase11_deployed_smoke_v2_marker.json` |
| Controlled restart | redeploy of commit `0d89f6e` (docs/evidence only) on the same volume, triggered by the push at 11:48Z; checked 11:58Z | — |
| Persistence after restart | marker survived: Accepted **68**, Pending **1**; 184 chunks; 38 / 44 verified; 8/8 pages, 0 exceptions, 0 errors | `eval/results/phase11_deployed_smoke_v3_after_restart.json` |
| Settings scheduler readiness (new, evidence-based) | "Configured · not verified — Implementation available (idempotent tick); external trigger declared as container_cron (declaration only, not verified); 1 evaluation/test fixture run(s) (not scheduled executions); no genuine scheduled execution recorded" | `eval/results/phase11_deployed_smoke_v5.json` |
| Harness note | runs 4 and 5 each missed one sidebar navigation (Canonical Library, then Official Sources): the h1 never changed within 90 s, with 0 exceptions and 0 errors. Both pages rendered in runs 1–3. Recorded as-is; no further sign-ins | `…_v4.json`, `…_v5.json` |

Not observable from outside: Railway's deployment list. The operator should confirm in the dashboard
that deployment `0d89f6e` became Active before 11:58Z, which makes the marker check a
restart-persistence check rather than a same-container read. The marker question stays in the demo
queue as labelled synthetic data. The genuine scheduled run (2026-12-14) is still pending.
