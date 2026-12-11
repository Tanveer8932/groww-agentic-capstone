# eval/

| Suite | Status | Files |
|---|---|---|
| Preliminary retrieval/routing (Phase 3) | **Run 2026-12-06** on the real corpus, deterministic path, synthetic questions | `datasets/retrieval_v1.yaml` (development, 43), `datasets/retrieval_holdout_v1.yaml` (held-out, 16), `run_retrieval_eval.py`; summary in `docs/retrieval-evaluation.md` |
| Feasibility, grounding (≥ 15 claims), compliance, privacy, edit correctness | Planned (Phase 9) | — |

```powershell
.\.venv\Scripts\python eval\run_retrieval_eval.py
.\.venv\Scripts\python eval\run_retrieval_eval.py --dataset eval\datasets\retrieval_holdout_v1.yaml --out eval\results\retrieval_holdout_v1.json
```

Results are written to `eval/results/` (gitignored) and summarised only from recorded runs.

## Phase 7

`results/phase7_approval_demo_v1.json` — official first run of
`python -m groww_capstone.jobs.approval_demo --week 2026-W38 --out eval/results/phase7_approval_demo_v1.json`
(isolated evaluation DB; synthetic questions; TEST approvals by an authenticated test operator;
dry-run and MOCKED MCP delivery; 0 genuine external operations). Summary: `docs/approval-evaluation.md`.

## Phase 9

`datasets/phase9_assembled_v1.yaml` — 26 SYNTHETIC investor questions (12 categories), written
before the first run. `results/phase9_evaluation_v1.json` — official first run of
`python -m groww_capstone.jobs.phase9_eval --out eval/results/phase9_evaluation_v1.json --demo-copy`
(2026-12-11T13:41:46Z; isolated evaluation DB; TEST operator approvals; dry-run delivery; 0 LLM
requests). Three trial runs without a results file preceded it; their fixes were evaluator-only
(see docs/phase9-evaluation.md). Reruns go to new files (`…_v2.json`); v1 is never overwritten.
