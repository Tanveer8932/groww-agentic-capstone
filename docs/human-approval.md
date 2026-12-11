# Human Approval Workflow (Phase 7)

Status: **implemented and verified offline** (automated tests and an isolated demonstration with
*test operators*). No production approval by a real operator has been recorded yet.

## 1. Scope

One central service (`groww_capstone.approvals.service.ApprovalService`) decides content for:

| Artefact | Target ID | Content that is approved (exact) |
|---|---|---|
| Investor factual reply | `reply_draft:<draft_id>` | body + `Source:` official URL + `Last updated from sources:` footer |
| Investor refusal / clarification / insufficient-evidence draft | `reply_draft:<draft_id>` | body (+ the original educational link where present) |
| Weekly pulse | `weekly_pulse:<run_id>` | the rendered pulse Markdown of the current revision |
| Canonical explainer | `canonical_explainer:<explainer_id>` | title, bullets and the two official sources with last-checked dates |

The UI (`app/pages/3_Approval_Center.py`) and CLI (`python -m groww_capstone.jobs.approvals`) call the
same service. There is no automatic approval, no status input, and no SQL shortcut.

## 2. Authentication and authorization

* Operators are configured in `OPERATOR_ACCOUNTS` (a `SecretStr`):
  `operator_id:pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>` (comma-separated). Generate a hash
  with `python -m groww_capstone.jobs.approvals hash-password` (prompts; prints the hash only).
* `OperatorAuthenticator.login` verifies the password in constant time (PBKDF2-SHA256, 310 000
  iterations) and creates a server-side session in `operator_sessions`; only the SHA-256 of the
  opaque token is stored. Five failures within 15 minutes lock the operator out.
* Every service call takes an `AuthenticatedOperator` — an object only the authenticator can
  construct — and re-checks the session row (expiry, revocation, account still configured). A
  client-supplied name is never trusted; Streamlit keeps only the opaque token.
* Approver IDs: `operator:<id>` (production), `test-operator:<id>` (automated tests and isolated
  evaluation databases). The service refuses test operators unless it was built for an isolated DB,
  and always when `APP_ENV=production`. Canonical reuse in production refuses `test-operator:` and
  `isolated-fixture:` approvers and any approval not written by `approval_service:v1`.
* Remaining deployment requirement: put the app behind SSO/OIDC or a reverse proxy with TLS
  (Phase 10). The built-in credential check is a minimal, documented mechanism.

## 3. State machine

```
artefact revision r (status in_review)
   │ preview (authenticated)          → pending content approval bound to (target, r, sha256), expires
   ├─ approve(approval_id, r, sha256) → approval approved; artefact content_approved / approved
   ├─ reject(approval_id, r, sha256, reason) → approval rejected; artefact rejected
   └─ edit(expected r, new content)   → revision r+1 (in_review); triggers invalidate approvals of r;
                                         new pending request for r+1; revision_edits audit row
approved content approval
   ├─ withdraw(reason)                → invalidated (cascades to action authorizations)
   └─ newer revision inserted         → invalidated (new_content_revision)
```

* Approval records: `pending → approved | rejected | invalidated`; `approved → invalidated |
  consumed` (action authorizations after a verified execution). Terminal states cannot change
  (trigger `trg_approval_terminal`).
* Reply drafts: approved and rejected replies are final (DB triggers on `reply_drafts` and
  `investor_questions`); a reply edit is only possible while it awaits review.
* Pulses and explainers may be edited after approval or rejection: the edit creates a new revision,
  supersedes older revisions, and invalidates their approvals.
* An approved explainer becomes the topic's only approved explainer; a previously approved
  explainer for the same topic is superseded and its approval invalidated in the same transaction.

## 4. Binding rules (exact)

A content approval binds: `target_type`, `target_id`, `content_revision`, `content_sha256`,
`action_type = content_review`, `approver_id`, `approver_kind`, `decided_at`, `decided_via`,
`decision_session_id`, `expires_at` (for the request). Binding columns are immutable
(`trg_approval_binding_immutable`, `trg_approval_binding_v6_immutable`); the decision is written once
(`trg_approval_decision_once`).

Before `approve` commits, the service re-validates: the operator session; the request is pending,
unexpired, for this target and revision; the echoed revision and hash equal the stored ones; the
stored content still re-hashes to the binding hash; and the artefact prerequisites below. The
decision and the artefact status change happen in one `BEGIN IMMEDIATE` transaction.

Approval prerequisites (`approvals.validation.approval_blockers`):

* Replies — reviewer verdict `pass` and no blocking finding on the current revision; question still
  awaiting review; factual replies: cited source still verified, at the cited revision, fresh, and
  the footer date equal to its current last-checked date.
* Pulses — reviewer `pass`, ≤ 250 words, exactly 3 quotes and 3 action ideas.
* Explainers — reviewer `pass`, and the Phase 6 integrity checks (re-rendered hash, two registered
  verified current fresh sources, claim evidence for every bullet).

## 5. Human edits and revalidation

`approvals/validation.py` runs privacy first (`guard_human_edit`, reject — never redact), then:

| Artefact | Rules |
|---|---|
| Factual reply | ≤ 3 sentences, no links in the body; every sentence must be found verbatim (whitespace-insensitive; drafter scaffolding allowed) in a chunk of the **same cited source at the same revision**; claim evidence recomputed; footer re-derived; then the full independent compliance reviewer must return `pass` (citation, scheme, plan, freshness, advice/comparison/return language, grounding). If the cited source changed, the edit is refused: a new evidence-backed draft is required. |
| Refusal / clarification / insufficient-evidence | ≤ 3 sentences; no digits (no factual claims), no links, no advice/recommendation/comparison/performance/return language; educational link unchanged. |
| Weekly pulse | Only the wording of the three action ideas may change. All other lines (week, period label, counts, ranks, themes, verbatim quotes, recurring-question counts, data notes) must be unchanged; ≤ 250 words; no new numbers, links or advice language; quotes and action/theme links copied to the new revision. |
| Canonical explainer | 1–6 bullets, each found verbatim in a chunk of one of the explainer's two sources at the current verified revision and on the explainer's topic; both sources must still support a bullet (exactly two relevant citations); facts-only language; title without numbers/links. |

On success the edit creates an immutable revision, recomputes the hash, invalidates approvals of
older revisions (DB triggers), records `revision_edits` (editor, before/after hashes, invalidated
count), returns a unified diff, and opens a pending request for the new revision.

## 6. Reviewer findings

Previews show the reviewer verdict and findings of the current revision. Factual reply edits store a
new `reviewer_results` row from the real compliance reviewer; non-factual reply edits store a
`human-edit-validator-v1` result; pulse edits add a `human_edit_validation` finding.

## 7. Commands

```powershell
python -m groww_capstone.jobs.approvals hash-password
$env:GROWW_OPERATOR_PASSWORD = "<your password>"   # or omit to be prompted
python -m groww_capstone.jobs.approvals pending  --operator alice
python -m groww_capstone.jobs.approvals preview  --operator alice --target weekly_pulse:<run_id>
python -m groww_capstone.jobs.approvals approve  --operator alice --target weekly_pulse:<run_id> --approval-id apr_... --revision 1 --sha256 <hash>
python -m groww_capstone.jobs.approvals reject   --operator alice --target reply_draft:<id> --approval-id apr_... --revision 1 --sha256 <hash> --reason inaccurate
python -m groww_capstone.jobs.approvals edit-reply|edit-pulse|edit-explainer ...
python -m groww_capstone.jobs.approvals history  --operator alice --target canonical_explainer:<id>
python -m groww_capstone.jobs.approvals withdraw --operator alice --approval-id apr_... --reason operator_withdrawn
python -m groww_capstone.jobs.approval_demo --week 2026-W38 --out <new results file>
```

## 8. Known limitations

* No production approval exists yet; every recorded decision so far is a labelled test approval.
* Operator authentication is a configured-credential mechanism; deployment needs TLS and preferably
  SSO (Phase 10). Lockout is per operator ID, not per client address.
* Pulse edits are deliberately narrow (action wording only). Edits needing new evidence require a
  new evidence-backed draft (rerun), by design.
