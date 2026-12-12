# Submission package — Groww Agentic Capstone

Submission deadline: **2026-12-20 23:59 IST**. **Status: not submitted yet.** Field 3 is still
waiting for the operator to record and upload the video.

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

The form has no credential field. The operator ID is `evaluator`. The password is **never** in this
repository, the video or any published text. The operator sends it privately: a private message
to the grader through the course channel, or a one-time secret link shared privately. Five failed
sign-ins lock the account for 15 minutes. Everything inside is labelled demonstration data, and
nothing can be sent externally (`EXTERNAL_ACTION_MODE=dry_run`, no MCP or LLM secrets). Full
procedure: [phase10-deployment.md](phase10-deployment.md#evaluator-access-phase-11).

## Evidence map

| Evidence | Kind | Where |
|---|---|---|
| Golden Dataset, Adversarial Tests, all scores | deterministic system evaluations + genuine live records | [EVALS_REPORT.md](EVALS_REPORT.md) |
| Official sources (registered / used / blocked / excluded) | registry + DB + index manifest | [SOURCE_MANIFEST.md](SOURCE_MANIFEST.md) |
| Deployment, corpus migration, resources, Dec 14 scheduler check | container verification | [phase10-deployment.md](phase10-deployment.md) |
| Requirements coverage | traceability | [requirements-matrix.md](requirements-matrix.md) |
| Architecture and setup | — | [README.md](../README.md), [deploy/README.md](../deploy/README.md) |

## Known limitations (also in README §14)

Reconstructed corpus (the five assignment URLs were unavailable). HDFC KIM PDFs are blocked by a
robots 403. No genuine scheduled weekly run before the Dec 14 slot check. Railway Free sleeps when
idle. Live Groq and MCP evidence is point-in-time (2026-12-10). The rotation of the Google OAuth
and MCP bearer credentials is still outstanding.

**Open operator decision:** the Phase 10 deployment seed (`deploy/seed/`) commits sanitized
full-text snapshots of the original 10 official pages to this public repository. Redistribution
rights for those copies were never established. Phase 11 did not extend this: the 28 new pages
are fetched by the deployment itself and only their hashes are committed. Decide whether to keep
or remove the Phase 10 copies; removing them requires a different seeding path for fresh volumes.

## Remaining operator actions

1. Record the video ([demo-script.md](demo-script.md)), upload it to Google Drive with *Anyone with
   the link → Viewer*, test the link signed out, and fill field 3.
2. Share the evaluator password privately with the grader.
3. After 2026-12-14 03:30 UTC, run the scheduled-run check
   ([procedure](phase10-deployment.md#phase-11-scheduled-run-verification)).
4. Rotate the Google OAuth and MCP bearer credentials before any further live use, and rotate the
   evaluator password after grading.
5. Submit the form with the five fields above.
