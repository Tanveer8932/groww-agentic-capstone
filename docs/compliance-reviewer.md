# Independent Compliance Reviewer (Phase 4)

`groww_capstone/compliance/reviewer.py` — Agent 3 of the investor loop, a separate module and graph
node. It enforces the **assignment's facts-only policy, informed by official guidance in the
corpus**. It is not a legal certification and does not make the system "SEBI compliant".

## 1. Inputs and independence

`review(ReviewInput, ReviewContext) -> ReviewerResult`

* Input: the sanitized question, the orchestrator's typed decision (requested topic, facet,
  scheme, plan, route), the unapproved candidate, the graded evidence chunk IDs, and the source IDs
  that were searched.
* Context: the source registry, per-source verification metadata (revision, last-checked time),
  a chunk lookup into the verified index, the clock, the freshness window, and (optionally) an LLM.
* It **re-derives** every judgement from the evidence. The Phase 3 grounding validator is re-run
  independently, and additional relationship, responsiveness, date, and route checks are added. It
  does not trust the RAG agent's own validation result.

## 2. Layers

1. **Deterministic (mandatory, decides).**
2. **Optional LLM second opinion** — only when layer 1 passes, only for factual drafts, closed list
   of concern codes, **warnings only**. It cannot clear a deterministic failure, and it is not even
   asked when layer 1 fails (`test_llm_second_opinion_never_overrides_deterministic_failures`).
   Provider failures are recorded as `llm_opinion: unavailable`.

## 3. Checks and finding codes

| Area | Status field | Codes |
|---|---|---|
| Responsiveness / topic | `responsiveness_status` | `non_responsive` (topic words absent; for topic-less or scheme-identity questions, < 50 % of the question's content words covered), `non_responsive_facet` (e.g. no "SIP" in a minimum-SIP answer; no documents/proofs in a KYC-documents answer; no duration in an exit-load-period answer), `sip_value_as_lumpsum`, `topic_mismatch`, `claim_evidence_off_topic`, `definition_instead_of_value`, `irrelevant_educational_link` |
| Scheme / plan | `responsiveness_status` | `wrong_scheme`, `other_scheme_named`, `generic_source_for_scheme_value`, `scheme_value_without_scheme`, `wrong_plan`, `other_plan_named`, `plan_not_specified` |
| Grounding | `grounding_status` | `unsupported_claim`, `claim_reference_mismatch`, `unsupported_number`, `missing_unit`, `omitted_condition`, `omitted_period_qualifier`, `value_attached_to_wrong_topic`, `value_from_other_plan`, `illustrative_value_as_fact`, `illustrative_calculation`, `unsupported_date`, `fetch_date_as_effective_date`, `effective_date_unsupported`, `fallback_documents_mismatch` |
| Citation | `citation_status` | `citation_count`, `citation_url_mismatch`, `unregistered_source`, `citation_source_unverified`, `citation_revision_mismatch`, `source_stale`, `footer_date_mismatch`, `footer_text_mismatch`, `educational_link_invalid`, `fallback_contains_link` |
| Compliance | `compliance_status` | `too_many_sentences`, `advice_language`, `recommendation_language`, `comparison_language`, `performance_language`, `return_calculation_language`, `return_prediction_language`, `internal_note_in_customer_text`, `message_not_code_owned`, `unanswerable_route`, `refusal_category_mismatch`, `canonical_reuse_not_enabled` |
| Privacy | `privacy_status` | `privacy_sensitive_output` (any detector finding in body, footer, note, title, options, documents) |

**Relationship checks** (not just matching words and numbers): every value/unit pair in a sentence
is located in the cited source's evidence lines; at least one supporting line must be about the
*requested* topic (else `value_attached_to_wrong_topic` — e.g. a TER percentage relabelled as the
exit load); supporting lines naming only another plan give `value_from_other_plan`; a supporting
line with a period qualifier ("financial year ended …", "as on …") requires the sentence to keep
it; for lock-in, expense-ratio, and minimum-investment values a conditional supporting line
requires the condition to be kept.

## 4. Verdict contract (`ReviewerResult`)

Fields: `verdict`, `findings` (check, code, severity, passed), `grounding_status`,
`responsiveness_status`, `citation_status`, `compliance_status`, `privacy_status`
(`pass | fail | not_applicable`), `evidence_refs` (chunk IDs checked), `remediation` (codes),
`rejected_chunk_ids` (excluded from a regeneration), `llm_opinion`, `reviewer_version`.

| Verdict | When | Graph action |
|---|---|---|
| `pass` | no blocking finding | finalize (awaiting human review) |
| `revise` | fixable by regeneration (responsiveness, relationship, conditions, unsupported claims, advice language, length, note leakage) | one regeneration if budget remains, else fallback |
| `refuse` | factual answer for a refused question; tampered refusal | code-owned refusal |
| `insufficient_evidence` | privacy finding; citation/source/freshness/footer problems; wrong scheme/plan; fallback/clarification tampering | code-owned fallback |
| `clarification_required` | scheme/plan required but not given | code-owned clarification |

A failed review of a code-owned outcome after an earlier failure ends in `finalize_fallback`
(minimal fallback, error code `terminal_review_failed`) — never another loop. All findings and
results for every round are persisted (`reviewer_results`, `reviewer_findings.review_round`) and
linked to the terminal draft.

## 5. Evidence

* Unit/integration: `tests/integration/test_phase4_reviewer.py` (28 tests) — every rejection case
  required by the Phase 4 spec, plus code-owned candidates and the LLM second opinion.
* Real corpus: 16/16 deterministic perturbations of real factual answers rejected, 0/3 false
  rejections of the unmodified answers (`docs/investor-evaluation.md`).

## 6. Limitations

* Responsiveness is rule-based (topic vocabulary, facets, lexical coverage). It can reject a
  relevant answer phrased without the expected words (fresh item f08) — the safe direction.
* `performance_language` / `return_prediction_language` reuse the scope router's question patterns;
  an official sentence containing such wording would be rejected (fallback), not passed.
* The LLM second opinion is untested against a real model.
