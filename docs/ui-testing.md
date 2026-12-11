# UI Testing (Phase 8)

All automated UI tests run offline with Streamlit `AppTest`, temporary databases, a fixture corpus
(hashing embedder), synthetic credentials and fake destinations. Nothing reaches the network.

## 1. Automated tests

| File | Tests | Covers |
|---|---|---|
| `tests/integration/test_phase8_ui.py` | 26 | Every page loads on an empty runtime (8); navigation shell switches through all pages; Overview counts equal DB queries; missing Groq/MCP states; configured-but-unverified states and **no secret rendered on any page** (key, token, doc ID, recipient, hash prefix); invalid-config safe message; question submission never echoes a PAN-shaped canary (UI and DB); draft detail with canonical reuse, explainer ID, 0 fresh retrievals, citation link, reviewer and execution-path tabs; metadata-only filters; live mode insufficient data; recurring 5/5 + measured word count + exact pulse text; library filtering and pending-never-reusable; forged session and wrong password give no controls; **full click-through** (below); disabled mode never executes; unknown outcome → reconciliation, no retry; revision-history diff; evaluations read real files and show *unavailable* when missing; Official Sources never fetches |
| `tests/unit/test_phase8_readmodels.py` | 11 | Health states never "live verified" from configuration and never echo secrets; missing-config states; `md_escape` neutralizes links/HTML/LaTeX/colour syntax; answer path from persisted fields; execution path only from recorded stages; explainer lifecycle (pending, superseded, stale); evaluation rows unavailable for missing files; catalogue files exist; exact pass/fail formatting; demo marker |
| Updated Phase 2/4/5/6/7 page tests | 1 split into 2, others repointed | Moved to `app/views/`; same assertions on privacy, absence of approve/send controls in queue and weekly pages, Approval Center gating |

### Click-through (`test_click_through_approve_reject_edit_authorize_and_dry_run`)

Signed in as `operator:carol` (exists only in the temporary runtime): exact pulse hash displayed →
approve canonical explainer (DB: `approved`, `approval_service:v1`, `operator:carol`) → reject a
reply with a reason (reply becomes final; no further controls) → edit pulse action wording (revision
2, unified diff shown, revision-1 request **invalidated**) → tampered quote edit **rejected by
revalidation** → approve revision 2 → Docs authorize button disabled until the confirmation box is
ticked → authorize Docs only (Gmail still unauthorized, its Execute disabled) → displayed payload
equals `build_payload` text and the authorized payload hash → destination masked, revealed only via
the authenticated toggle, never stored in session state → dry-run execute Docs → separately
authorize and dry-run Gmail → zero MCP tool calls.

## 2. Real-index walkthrough (opt-in)

`eval/run_ui_walkthrough.py` drives the ten demonstration steps through the real pages on a copy of
the isolated demo DB, with the real BGE index and agents. First recorded run:
`eval/results/phase8_ui_walkthrough_v1.json` — see [demo-walkthrough.md](demo-walkthrough.md).

## 3. Not automated (manual steps)

| Interaction | Why | Manual verification |
|---|---|---|
| CSV upload widget | AppTest has no `file_uploader` driver | Weekly Pulse → *Import a review CSV* → choose a small CSV → *Import CSV* → summary shows imported / rejected / duplicates; no row text is shown. Service path covered by Phase 5 ingestion tests. |
| Live delivery | Requires your authorization and real credentials | [live-integration-setup.md §3a](live-integration-setup.md) |
| Visual layout | Not assertable in AppTest | §4 |

## 4. Visual check (actual screenshots)

The app was served locally against a scratch copy of the walkthrough data and captured with the
built-in Microsoft Edge headless screenshot (`msedge --headless=new --screenshot`; no automation
framework installed). Desktop 1440 px: Overview, Investor Queue, Weekly Pulse, Canonical Library,
Approval Center (unconfigured state), Official Sources, Evaluations, Settings. Narrow: 500 px.

Findings fixed from the screenshots: `/overview` route 404 (default page is `/`), truncated metric
labels, clipped header disclaimer, duplicate sidebar disclaimer, truncated chart labels (switched to
an Altair bar chart with a wide label limit), long data-label badges, and a forced-open sidebar that
covered content on narrow screens (`initial_sidebar_state="auto"`).

Limitations: Chromium headless on Windows does not render narrower than about 500 px, so a true
390 px phone viewport could not be captured (the 390 px captures were crops of a 500 px layout).
At 500 px columns stack, the sidebar collapses and tabs scroll horizontally without page overflow.
The signed-in Approval Center was verified through AppTest, not a screenshot (headless capture
cannot sign in). Screenshots were kept in the session scratch folder, not committed.
