# Submission package — Groww Agentic Capstone

Submission deadline: **2026-12-20 23:59 IST**. The operator plans to submit on **2026-12-12**.
**Status: not submitted yet.** Field 3 is still waiting for the operator to record and upload the
video. The final closure verification (below) was run on 2026-12-12.

## The five required fields

| # | Field | Value | Status |
|---|---|---|---|
| 1 | GitHub repository | https://github.com/Tanveer8932/groww-agentic-capstone | Ready |
| 2 | Deployed application | https://groww-agentic-capstone-production.up.railway.app/ | Ready (sign-in required; see *Evaluator access*) |
| 3 | Five-minute demo video (Google Drive, *Anyone with the link → Viewer*) | **Pending: operator recording and upload** (script and steps: [demo-script.md](demo-script.md)) | Not recorded |
| 4 | Evaluation report (Golden Dataset, Adversarial Tests, scores) | https://github.com/Tanveer8932/groww-agentic-capstone/blob/main/docs/EVALS_REPORT.md | Ready |
| 5 | Source Manifest (30+ official URLs actually used) | https://github.com/Tanveer8932/groww-agentic-capstone/blob/main/docs/SOURCE_MANIFEST.md | Ready: 44 registered, **38 verified and indexed**, 184 chunks |

## Short project description (paste into the form if asked)

> **Groww Support Intelligence** is an independent educational capstone, not affiliated with
> Groww. It is a privacy-first, human-approved multi-agent system built with LangGraph,
> Streamlit, FastEmbed + BM25 hybrid Agentic RAG and an existing Google Workspace MCP server.
> The investor loop answers mutual-fund questions only from 38 verified official HDFC Mutual Fund,
> AMFI and SEBI pages, with an independent compliance reviewer. Answers are at most three
> sentences with exactly one citation; advice, comparisons and projections are refused; missing
> details get a clarification; missing evidence gets an honest fallback. The weekly loop turns
> Google Play reviews into a pulse of 250 words or fewer. The loops feed each other: questions asked
> five or more times enter the pulse, and approved explainers are reused with zero fresh retrieval.
> Every output needs human approval, and each Google Docs append or Gmail draft needs its own
> authorization. Evaluation: assembled golden set 26/26 outcomes; expanded-corpus golden set 23/27
> (21/27 first run); adversarial suite 59/59 (52/58 first run); 38/38 grounded claims; 0 privacy
> leaks. One genuine live Docs append and one live Gmail draft were verified. It is deployed on
> Railway as an access-protected, dry-run demonstration.

## Evaluator access

The form has no password field, so the password never goes into the form, this repository, the
video or any published text.

1. Put **only** this text into the form's notes or description field (or the deployed-app field, if
   it allows text): *"Access-protected demo. Operator ID: `evaluator`. The password is sent
   privately to the grader through the course channel."*
2. Send the password privately, by one of these routes:
   * a private message to the grader or instructor through the course LMS or official course e-mail; or
   * a one-time, self-destructing secret link (expires after one view or 7 days), whose URL is
     itself sent privately.
   Never use a public forum, a shared group chat, a GitHub issue or the video.
3. Copy the password from the local secret store
   (`%LOCALAPPDATA%\groww-agentic-capstone\deploy-secrets\evaluator_password.txt`) without
   displaying it on screen, for example `Get-Content <path> | Set-Clipboard`. Clear the clipboard
   afterwards.
4. Tell the grader: five failed sign-ins lock the account for 15 minutes; Railway Free can take
   about 30 seconds to wake; everything inside is labelled demonstration data; nothing can be sent
   externally (`EXTERNAL_ACTION_MODE=dry_run`, no MCP or LLM secrets in the deployment).
5. After grading, rotate the password: run `jobs.approvals hash-password` locally, replace the
   `evaluator` entry in Railway → service → Variables → `OPERATOR_ACCOUNTS`, then redeploy.

Background: [phase10-deployment.md](phase10-deployment.md#evaluator-access-phase-11).

## Final closure verification (2026-12-12)

| Check | Result | Evidence |
|---|---|---|
| Full offline regression suite | 891 passed, 0 failed, 0 skipped | `pytest` |
| Assembled edit isolation, step 1 (previously skipped) | **Verified.** A genuinely grounded edit (an official sentence from an on-topic chunk of the cited HDFC ELSS page revision) created revision 2. The revision-1 pending request was invalidated. The stale revision-1 approval was refused (`stale_preview`), and so was the mismatched hash. Draft B and its pending request were unchanged. 16 off-topic candidates were correctly rejected first. The reviewer is unchanged; only the evaluator's candidate selection was fixed. | `eval/results/phase11_assembled_v2_edit_isolation.json`; [EVALS_REPORT.md §9](EVALS_REPORT.md#9-human-approval-and-edit-isolation) |
| Same re-run: investor outcomes, claims, external operations | 26/26, 38/38 grounded, 0 genuine external operations | same file |
| Deployed health | `/_stcore/health` 200 `ok`; HTTPS 200 | curl, 2026-12-12 |
| Hosted sign-in, 44 / 38 sources, 184 chunks, `dry_run`, schema v7 | see the hosted check row in [phase10-deployment.md](phase10-deployment.md#final-closure-hosted-check-2026-12-12) | `eval/results/phase11_deployed_final_v1.json` |
| Four submission links (signed out) | GitHub repo, deployed app, EVALS_REPORT, SOURCE_MANIFEST: all HTTP 200; repository public | curl, 2026-12-12 |
| Scheduler | Implemented (idempotent tick, `scheduler_runs` UNIQUE slot claim, supercronic hourly at :15 in the container); tests pass. **No genuine scheduled weekly execution has occurred as of 2026-12-12.** Manual and evaluation ticks are not counted. | `docs/scheduling.md`; Settings row in `phase11_deployed_smoke_v5.json` |

## Evidence map

| Evidence | Kind | Where |
|---|---|---|
| Golden Dataset, Adversarial Tests, all scores | deterministic system evaluations + genuine live records | [EVALS_REPORT.md](EVALS_REPORT.md) |
| Official sources (registered / used / blocked / excluded) | registry + DB + index manifest | [SOURCE_MANIFEST.md](SOURCE_MANIFEST.md) |
| Deployment, corpus migration, resources, Dec 14 scheduler check | container verification | [phase10-deployment.md](phase10-deployment.md) |
| Requirements coverage | traceability | [requirements-matrix.md](requirements-matrix.md) |
| Architecture and setup | — | [README.md](../README.md), [deploy/README.md](../deploy/README.md) |

## Known limitations (also in README §14)

* Reconstructed corpus: the five assignment URLs were unavailable (IR-05 partial). HDFC KIM PDFs
  are blocked by a robots 403.
* Expanded-corpus golden set: 23/27 (x04, x10, x13, x18 fall back safely or cite a less responsive
  sentence).
* **No genuine scheduled weekly execution has occurred as of submission (2026-12-12).** The first
  configured slot is Monday 2026-12-14 09:00 IST. With no live reviews in the demo, that run would
  end in `insufficient_data`. Railway Free sleeps when idle, so the trigger fires only while awake.
* Railway restart persistence: the synthetic marker survived the redeploys after the pushes of
  `0d89f6e` and of the final closure commit. The operator still has to confirm in the dashboard
  that a new deployment became Active on the same volume (see *Remaining operator actions*).
* Live Groq and MCP evidence is point-in-time (2026-12-10). The deployment is dry-run only.
* Rotation of the previously exposed Google OAuth and MCP bearer credentials is still outstanding
  (an operator action).

### Seed snapshot redistribution (resolved as far as is safe without history rewrite)

`deploy/seed/` (Phase 10) commits sanitized extracts of the original 10 official pages (HDFC MF,
AMFI, SEBI). They are in the snapshots, in the index chunks and, as short quotes, in the demo DB.
No reuse licence was established.

**Done:** [deploy/SEED_NOTICE.md](../deploy/SEED_NOTICE.md) states publisher attribution, that all
rights stay with the publishers, the non-commercial educational purpose, non-affiliation and
removal on request. Phase 11 pages are hash-pinned only and are not redistributed.

**Not done, deliberately:**

* *Deleting the files from `main`.* They would stay in Git history, so deletion would not remove
  the copies. It would also break fresh-volume seeding (`entrypoint.sh` copies `deploy/seed/index`
  and `deploy/seed/sources/snapshots`). The existing Railway volume would not be affected.
* *Purging history.* This needs `git filter-repo` plus a force-push, which needs explicit owner
  authorization.

If a publisher asks for removal, or the owner decides on removal:

1. Replace the seed with a fetch-on-first-start path, as already used for Phase 11 pages
   (`jobs.corpus_migrate`).
2. Delete `deploy/seed/sources/snapshots/` and `deploy/seed/index/chunks.jsonl`, and re-seed the
   demo DB.
3. With explicit authorization, purge history and force-push.

## Remaining operator actions

1. **Railway persistence confirmation (dashboard, about 2 minutes).**
   * Railway → project → service → **Deployments**: confirm that the deployment for the final
     closure commit (and earlier `0d89f6e`) shows **Active**, and that the previous deployment
     shows *Removed*.
   * **Volumes** (or service → Settings → Volumes): confirm that the same volume is still attached
     at `/data`, with the same volume name/ID before and after.
   * Optional: the deploy logs show `deploy.corpus_migration` → `already_applied` and **no**
     `deploy.seed demo_db copied` line, which proves that the DB was not re-seeded.
2. Record the video ([demo-script.md](demo-script.md)). Upload it to Google Drive with *Anyone with
   the link → Viewer*, test the link signed out, and fill field 3.
3. Send the evaluator password privately (see *Evaluator access*).
4. Rotate the exposed credentials (checklist in [deploy/README.md](../deploy/README.md#credential-rotation-checklist-operator-before-any-future-live-use)).
   Rotate the evaluator password after grading.
5. Optional, after 2026-12-14 03:30 UTC: run the scheduled-run check
   ([procedure](phase10-deployment.md#phase-11-scheduled-run-verification)). Submission does not
   wait for it.
6. Submit the form with the five fields above.
