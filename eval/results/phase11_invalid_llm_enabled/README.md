# Invalid Phase 11 runs — not counted

The two JSON files in this folder were produced on 2026-12-11 by `eval/run_investor_eval.py`
while the local `.env` had `RAG_USE_LLM=true` (live Groq drafting, enabled in Phase 8.1). The
runner hard-coded `"llm_used": false` and the label "offline deterministic (no LLM)" but did **not**
force the LLM off, so these files are **mislabelled**: the investor drafts in them were written by
the live Groq model (an unrecorded number of requests; the evaluation DB was in memory).

They are kept, unedited, for transparency and are **not** used for any reported score.

What changed: `eval/run_investor_eval.py` now forces `rag_use_llm=False` and
`weekly_use_llm=False`, and every Phase 11 evaluation was re-run with
`RAG_USE_LLM=false WEEKLY_USE_LLM=false` set in the shell. Valid deterministic reruns:
`eval/results/phase11_investor_regression_postexpansion_v2.json` and
`eval/results/phase11_investor_regression_postfix_v2.json` (see `docs/EVALS_REPORT.md`).

Observed in these LLM-enabled runs (diagnostic only): retrieval routing unchanged; one
regression item (h02, ELSS lock-in) produced a paraphrase without the literal "3 years" once, and
a diagnostic loop showed six different live paraphrases for the same question — the expected
non-determinism of live generation, which is why the scored evaluations are deterministic.
