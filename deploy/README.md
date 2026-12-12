# Deployment (Phase 10)

One Railway service built from the repository `Dockerfile`. One container runs:

| Process | Role |
|---|---|
| Streamlit (foreground, `$PORT`, `0.0.0.0`) | The eight-page dashboard, behind an application-wide operator sign-in (`APP_ACCESS_MODE=operator`) |
| supercronic (background) | Runs `python -m groww_capstone.jobs.scheduler tick --trigger scheduler` hourly at :15 UTC; the configured slot is Monday 09:00 Asia/Kolkata |
| tini (PID 1) | Signal handling and zombie reaping |

Both processes use the same persistent volume at **`/data`** (SQLite DB, index, snapshots), so the
scheduler and the dashboard share durable storage. Railway terminates HTTPS at its edge.

```
Browser ──HTTPS──▶ Railway edge ──▶ container: Streamlit ──┐
                                     supercronic ── tick ──┼──▶ /data (Railway Volume)
                                                           │      demo/phase9_demo.db (SQLite v7)
                                                           │      index/  sources/snapshots/
                                                           │      models -> /opt/models (baked in image)
Existing MCP service (separate Railway service) ◀── never called: EXTERNAL_ACTION_MODE=dry_run
```

## What the image contains

* Dependencies constrained to the tested local environment (`deploy/constraints.txt`, Python 3.12).
* The FastEmbed model `BAAI/bge-small-en-v1.5` baked into `/opt/models` at build time (never
  downloaded at startup).
* `deploy/seed/` (built by `deploy/make_seed.py`, digests in `deploy/seed/seed_manifest.json`):
  the official-source index, sanitized snapshots of the registered public official pages, and the
  **isolated Phase 9 demonstration database** (historical reviews labelled historical, synthetic
  investor questions and review fixtures, TEST approvals by an evaluation operator, dry-run
  execution records only). The genuine local runtime database is never packaged.
* `eval/results/*.json` — the evaluation evidence the Evaluations page reads.

## Startup (`deploy/entrypoint.sh`) — idempotent, non-destructive

1. Copies seed files to `/data` **only where missing** (an existing DB is never overwritten).
2. `python -m groww_capstone.jobs.init_db` — checksummed migrations; a no-op at schema v7.
3. **Phase 11:** `python -m groww_capstone.jobs.corpus_migrate apply` (timeout 240 s, non-fatal) —
   versioned, additive corpus + index migration from `deploy/corpus/corpus_v2.json` (pinned URLs and
   content hashes only; the container fetches the official pages itself, robots.txt honoured).
   Backs up the DB and index first, restores the previous index on any failure, and is a no-op once
   applied. Status: `docker exec … python -m groww_capstone.jobs.corpus_migrate status`; history in
   `/data/corpus_migrations.json`; rollback: `… corpus_migrate rollback` (then `apply --resume`).
4. Starts supercronic, then `exec`s Streamlit.

**Demo reset (demo DB only):** set `DEMO_RESET_ID` to a new value (e.g. `reset-2`) and redeploy;
the demo DB is re-seeded and the previous file kept as `phase9_demo.db.before-reset-<UTC>`.

## Measured resources (local Docker, `--memory 512m`, same image)

| Measure | Value |
|---|---|
| Image size | 1.22 GB (Railway Free limit 4 GB) |
| Idle memory (Streamlit + supercronic) | ~53–66 MiB |
| Peak container memory while answering an investor question (FastEmbed + LangGraph) | 329 MB (`memory.peak`) |
| Volume data | 2.1 MB (model is in the image, not the volume) |
| Phase 11 first start with corpus migration (Phase 10 volume) | healthy after 129 s; peak 355 MiB; volume +~1.5 MB (index 620 KB, snapshots 876 KB, DB backup) |
| Phase 11 restart after migration | `already_applied`, healthy in 10 s |

Railway Free plan (per Railway docs, checked 2026-12-11): 0.5 GB RAM and 1 vCPU per service,
0.5 GB volume, 4 GB image, $1/month usage credit, services **sleep when idle**. The app fits the
limits. Consequences disclosed: while the service sleeps no cron trigger fires; the hourly trigger
catches up the most recent due slot after the service wakes. The monthly credit is shared with the
MCP service. A paid plan is not required for the demonstration and was not purchased.

## Railway setup (dashboard, from GitHub)

1. Railway → **New Project → Deploy from GitHub repo** → `Tanveer8932/groww-agentic-capstone`
   (or add a new service to the existing project that hosts the MCP server).
2. Service → **Settings**: builder Dockerfile is picked up from `railway.toml`
   (health check `/_stcore/health`, restart on failure).
3. Service → **Volumes → Add Volume**, mount path **`/data`**.
4. Service → **Variables** (Railway's secret store; never commit values):

   | Variable | Value |
   |---|---|
   | `OPERATOR_ACCOUNTS` | `evaluator:<hash>` and optionally `,<your-id>:<hash>` — hashes from `python -m groww_capstone.jobs.approvals hash-password` run locally (only the hash goes into Railway) |
   | `GOOGLE_DOCS_DOCUMENT_ID` | `DEMO_DRY_RUN_PLACEHOLDER_DOC_0001` (fictional; dry-run only, no network call) |
   | `GMAIL_DRAFT_RECIPIENTS` | `demo-recipient@example.invalid` (fictional; dry-run only) |

   Already set by the image (override only deliberately): `APP_ENV=production`,
   `APP_ACCESS_MODE=operator`, `EXTERNAL_ACTION_MODE=dry_run`, `RAG_USE_LLM=false`,
   `WEEKLY_USE_LLM=false`, `RUNTIME_DATA_DIR=/data`,
   `DATABASE_URL=sqlite:////data/demo/phase9_demo.db`, `WEEKLY_SCHEDULE_PLATFORM=container_cron`.
   **Do not set** `GROQ_API_KEY`, `MCP_ENDPOINT` or `MCP_BEARER_TOKEN` in the demo deployment.
5. Service → **Settings → Networking → Generate Domain** (HTTPS `*.up.railway.app`).
   **The domain's target port must equal the port Streamlit actually listens on**, i.e. the `PORT`
   value Railway injects into the container (the entrypoint uses `--server.port=$PORT`, falling back
   to 8501 only when `PORT` is unset). Read the real port from the deploy log line
   `URL: http://0.0.0.0:<port>` and set the domain's target port to that number. Do not rely on the
   Dockerfile's `EXPOSE 8501`, which is documentation only.
6. Deploy. Check `https://<domain>/_stcore/health` returns `ok`, then sign in as `evaluator`.

### Troubleshooting: "Application failed to respond" while the deploy log shows Streamlit running

Observed in this deployment on 2026-12-11: the service was Online, the volume was mounted, schema v7
was initialised and the demo DB was seeded, but the public URL returned Railway's
application-failed-to-respond page. Cause: the public domain targeted port **8501** while Railway had
injected `PORT=8080`, so Streamlit was listening on `0.0.0.0:8080` and nothing answered on 8501.
Fix: Service → Settings → Networking → edit the domain's target port to **8080** (the injected
`PORT`). No rebuild, variable change or volume change is needed. Afterwards `/_stcore/health`
returned `ok` over HTTPS. Record: [docs/phase10-deployment.md](../docs/phase10-deployment.md) §2.

## Evaluator access procedure

Phase 11 procedure (private credential sharing, no public mode): see
[docs/phase10-deployment.md](../docs/phase10-deployment.md#evaluator-access-phase-11).

The whole application requires a sign-in. Give evaluators the URL and the `evaluator` operator ID
and share the password **privately** (e.g. in the submission form's private notes), never in the
repository. Sign-in has a lockout after repeated failures (`OPERATOR_LOCKOUT_THRESHOLD`). Signed-in
evaluators can approve demo content and run **dry-run** deliveries only; nothing is sent.

## Safeguards

* Whole-app access gate (Phase 7 PBKDF2 operator accounts + server-side sessions + lockout).
* `EXTERNAL_ACTION_MODE=dry_run`; no MCP endpoint or token configured → live writes impossible.
* No LLM key → deterministic agents only (no paid analysis can be triggered).
* Upload limit 5 MB, XSRF protection, error details hidden from the browser
  (`client.showErrorDetails = "none"`), one replica, platform memory cap.
* The scheduler tick never approves, authorizes or executes; live reviews only, never historical
  substitution (in the demo there are none → `insufficient_data` / `no_live_data`).

## Credential rotation checklist (operator, before any future live use)

Earlier OAuth material and the MCP bearer token were exposed in local files and terminal sessions
during Phase 8.1 troubleshooting. The demo deployment uses neither. Rotation is safe at any time,
because the dashboard deployment does not depend on these values. Do it in this order, and never
paste a value into chat, issues, commits, screenshots or logs.

**A. Google OAuth client secret**

1. Google Cloud Console → select the project used by the MCP server → **APIs & Services →
   Credentials** → *OAuth 2.0 Client IDs* → open the client used by the MCP server.
2. **Add secret**. Copy the new secret straight into your local MCP `.env` (`GOOGLE_CLIENT_SECRET`),
   outside this repository.
3. On the old secret: **Disable**, then **Delete**. If the console offers only *Reset secret*, use
   it; that replaces the old secret immediately.

**B. Google refresh/access tokens**

4. https://myaccount.google.com/connections (Google Account → Security → *Your connections to
   third-party apps & services*) → the MCP app → **Delete all connections**. This revokes every
   refresh token issued to it.
5. In your local MCP checkout, with `GOOGLE_TOKEN_STORE_PATH` pointing **outside any Git
   repository**, run `npm run auth -- --callback-server`. Sign in with the intended Google account
   only, then run `npm run tokens:env`.
6. Railway → **MCP service** → Variables: replace `GOOGLE_CLIENT_SECRET` and `GOOGLE_TOKENS_JSON`
   (paste them directly; never echo them in a terminal that is recorded). Let the service redeploy.
   Then delete the local token file.

**C. MCP bearer token**

7. In the MCP checkout, run `npm run auth:token`. It prints a new token and its SHA-256.
8. Railway → MCP service → Variables → `MCP_AUTH_TOKEN_SHA256`: replace the old hash with the new
   one. Do not append, or the old token keeps working. Redeploy.
9. Put the plaintext only in this project's local `.env` as `MCP_BEARER_TOKEN`. Clear the terminal
   scrollback.
10. Check (offline): an unauthenticated request to the MCP root must return `401`. Only run a live
    `jobs.approvals mcp-smoke` if you separately decide to authorize live use.

**D. Others:** rotate the Groq API key in the Groq console (local `.env` only), and the
`evaluator` password after grading (`jobs.approvals hash-password` → Railway `OPERATOR_ACCOUNTS`).

Finally, search your local shell history and scratch files for old values and delete them. The old
values are not in this repository: a full-history scan on 2026-12-12 for Google client-secret,
access-token, refresh-token and Groq key patterns matched only synthetic test fixtures.

## Smoke test inside the container

```sh
GROWW_OPERATOR_PASSWORD=... python deploy/smoke_pages.py --operator evaluator
```

Drives the real shell with Streamlit AppTest: gate shown before sign-in, wrong password refused,
sign-in, all eight pages rendered (JSON counts only; read-only).

## Rebuilding the seed

```powershell
.\.venv\Scripts\python deploy\make_seed.py --demo-db <runtime>\demo\phase9_demo_<stamp>.db
```

The index and snapshots come from `python -m groww_capstone.jobs.sources ingest` (registered
official pages only, robots.txt honoured) and `python -m groww_capstone.jobs.index build`; the demo
DB from `python -m groww_capstone.jobs.phase9_eval --out <new file> --demo-copy`.
