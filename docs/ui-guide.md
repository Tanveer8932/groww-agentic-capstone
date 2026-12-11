# UI Guide — Groww Support Intelligence (Phase 8)

*Agentic RAG · Investor Support · Product Feedback.* An independent educational capstone prototype.
It is not operated, endorsed, or deployed by Groww. Facts come only from verified official sources;
nothing in the interface is investment advice.

Run: `.\.venv\Scripts\python -m streamlit run app/streamlit_app.py`

## 1. Structure

| Layer | Location | Role |
|---|---|---|
| Shell | `app/streamlit_app.py` | `st.navigation` with four sections; no business logic |
| Pages | `app/views/*.py` | One file per page; call existing services only |
| Read models | `src/groww_capstone/ui/readmodels.py` | Read-only parameterized SELECTs, health states, evaluation catalogue |
| Components | `src/groww_capstone/ui/components.py` | Header, status badges, metric cards, citations, findings, data labels, safe errors |
| Runtime | `src/groww_capstone/ui/runtime.py` | Settings/storage helpers; caches keyed by index directory |
| Theme | `.streamlit/config.toml` | Light theme, design tokens, `showErrorDetails = "none"`, 5 MB upload limit |

The Phase 2–7 pages (`app/pages/1_Investor_Queue.py`, `2_Weekly_Feedback.py`,
`3_Approval_Center.py`) were replaced by `app/views/`, so there is one implementation per page.

## 2. Navigation

| Section | Page | URL path |
|---|---|---|
| Dashboard | Overview | `/` |
| Investor loop | Investor Queue | `/investor-queue` |
| Feedback loop | Weekly Pulse · Canonical Library | `/weekly-pulse` · `/canonical-library` |
| Governance | Approval Center · Official Sources · Evaluations · Settings | `/approval-center` · `/official-sources` · `/evaluations` · `/settings` |

## 3. Design system

Tokens (`config.toml` and the constant stylesheet): accent `#00B386`, text `#1B2430`, secondary
text `#64748B`, page `#F7F9FC`, cards `#FFFFFF`, border `#E2E8F0`, radius 0.5 rem; success / warning
/ error use Streamlit's green / orange / red badge palette. Native components only (`st.metric`
with borders, `st.badge`, `st.container(border=True)`, tabs, `st.graphviz_chart`, an Altair bar
chart). The only CSS targets `st-key-app-header` and `st-key-app-disclaimer` (classes Streamlit
documents for keyed containers), never generated class names.

Status vocabulary (`components.STATUS`) is shared by every page, e.g. *Awaiting human review*,
*Approved*, *Rejected*, *Dry run · nothing sent*, *Outcome unknown*. Data-origin badges:
**HISTORICAL · past period, not current**, **SYNTHETIC · not investor activity**, **LIVE uploaded
data**, **MOCKED**, **DRY RUN**. Integration states: *Not configured*, *Configured · not verified*,
*Offline tested only*, *Verified locally*, *Live verified*, *Disabled*, *Not implemented*,
*Unavailable or failed*. Only checks that actually ran (index manifest verification, database
schema) are green; an environment variable alone is never green, and the application records no
live verification, so *Live verified* is not currently reachable.

## 4. Pages

**Overview** — live counts (questions split into user-submitted vs synthetic; drafts awaiting /
approved / rejected; historical reviews; live reviews this and last IST week; weekly runs; pulses
to approve; verified sources; pending and approved explainers; pulses awaiting Docs/Gmail
authorization; authorized-but-unexecuted actions; execution status summary), the latest run, a
workflow diagram of both loops and the approval gate, integration health, and quick links.

**Investor Queue** — privacy-safe form (clears on submit; text never echoed), origin selector
(synthetic default), *Process pending questions* and *Process this question*, filters on status,
origin and stored metadata (never question text), and a detail view with tabs: *Customer-facing
draft* (exact text, kind, answer path — fresh retrieval / canonical reuse / refusal / clarification
/ insufficient evidence — official citation link with revision and last-checked date, footer;
canonical reuse shows explainer ID, revision, fresh retrieval calls and reviewer verdict),
*Independent reviewer* (per-round status table and findings grouped into compliance, grounding,
responsiveness, privacy/other), *Execution path* (only persisted stage events: Intake →
Orchestrator → Agentic RAG → Independent Reviewer → Awaiting Human Review), *Internal routing note*.
No approve/edit/reject controls here.

**Weekly Pulse** — historical/live switch, explicit IST ISO week, previous-complete-week option
(live), synthetic-questions demonstration switch, stored date range, review counts, CSV import;
run summary (reviews, eligible, excluded with reasons, unclassified, external actions, status,
data labels); tabs: themes (≤ 5, top-3 cards, horizontal bar chart, table, traceable internal review
IDs), weekly pulse (measured word count vs 250, quotes 3/3, actions 3/3, structure check, exact
stored text, quotes as plain text with offsets, action proposals with evidence IDs, recurring
confusion, data limitations), recurring questions (threshold indicator and progress, sanitized
representative question, occurrence IDs, synthetic warning), canonical explainers (every attempted
topic; completed ones with bullets, two official links, claim evidence; blocked ones with reasons),
validation findings.

**Canonical Library** — filters (topic, scheme, plan, approval state, reuse eligibility, freshness,
origin), lifecycle states (pending, approved, rejected, superseded, stale), detail with exact
revision and hash, bullets, original sources with freshness, claim evidence, origin (question groups
/ review IDs), approval history, reuse history with zero-retrieval count, and blocked topics.
Eligibility is `SqliteCanonicalReuse.record_eligibility` — the existing validator — so a pending
explainer is never shown as reusable.

**Approval Center** — operator sign-in (PBKDF2, server-side session re-resolved on every action);
tabs: investor replies, weekly pulses, canonical explainers (each with exact artifact, revision,
SHA-256, content, citations, reviewer findings, blockers, diff, *Approve this exact revision*,
*Reject* with reason, and an *Edit* form explaining which fields are editable and why), approved
artifacts, revision history (any two revisions diffed), Google Docs delivery, Gmail draft delivery
(destination masked with an authenticated reveal, exact payload, included revisions, content and
payload hashes, authorization state, confirmation checkbox, *Authorize this action only*, separate
*Execute*), execution ledger with reconciliation for unknown outcomes (no retry control).

**Official Sources** — reconstructed-corpus disclosure, counts, freshness policy, corpus
limitations (registry blockers; `groww.in/pricing` candidate not registered; Direct Plan only),
filterable registry table (publisher, link, category, scheme, plan, verification, fetch status,
revision, last checked, effective date, freshness, chunks) and per-source topic coverage. Never
fetches.

**Evaluations** — key results and every result file from `eval/results/`, labelled by split
(development, holdout, regression, demonstration, smoke), data (synthetic / real historical / real
corpus), first run vs post-fix, and mocked or dry-run external operations. Missing files show as
unavailable. The Phase 9 assembled-system evaluation (results, claim table, privacy scans) is read from `eval/results/phase9_evaluation_v1.json`; scheduler status appears on Overview, Weekly Pulse and Settings.

**Settings** — non-sensitive configuration (environment, backend, schema version, timezone, review
mode, freshness policy, LLM provider/model, LLM switches, key/MCP/destination presence as
configured/not configured, operator count, execution mode, scheduler) and readiness. No forms.

## 5. Requirement coverage (UI-01 … UI-07)

| ID | Requirement | Where |
|---|---|---|
| UI-01 | Investor question queue | Investor Queue (submit, process, filter, status) |
| UI-02 | Reply drafts with citation and reviewer result | Investor Queue detail tabs; Approval Center replies |
| UI-03 | Weekly pulse | Weekly Pulse → *Weekly pulse* tab; Approval Center pulses |
| UI-04 | Themes and counts | Weekly Pulse → *Review themes* (chart + table + traceability) |
| UI-05 | Official sources | Official Sources page; citations on every page |
| UI-06 | Approvals and external actions | Approval Center (content decisions, separate Docs/Gmail, ledger) |
| UI-07 | Canonical explainers | Canonical Library; Weekly Pulse → *Canonical explainers* |

Evidence: [ui-testing.md](ui-testing.md).
