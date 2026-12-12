"""Phase 11 routing regression for the deterministic scope router (no LLM, no network).

    .venv\\Scripts\\python eval\\run_routing_regression.py --out eval/results/<new file>.json

Runs ``eval/datasets/phase11_routing_regression_v1.yaml`` through the privacy guard and
``rag.scope.classify_scope`` (the authoritative routing step that runs before any retrieval).
Questions are SYNTHETIC. Writes IDs, expected/actual route + category + reason code only.
An existing results file is never overwritten.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

from groww_capstone.knowledge.source_registry import default_registry_path, load_registry
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.rag.scope import classify_scope
from groww_capstone.timeutils import isoformat_utc, utc_now

ROOT = Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=str(ROOT / "datasets" / "phase11_routing_regression_v1.yaml"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", default="first run")
    args = ap.parse_args(argv)
    out = Path(args.out)
    if out.exists():
        print("refused: results file exists (never overwritten)")
        return 2
    registry = load_registry(default_registry_path())
    items = yaml.safe_load(Path(args.dataset).read_text(encoding="utf-8"))["items"]
    rows = []
    for it in items:
        q = guard_investor_question(it["question"]).value
        d = classify_scope(q, registry)
        ok = d.route.value == it["expect_route"] and d.category.value == it["expect_category"]
        rows.append({"id": it["id"], "origin": it["origin"], "question": it["question"],
                     "expected_route": it["expect_route"], "actual_route": d.route.value,
                     "expected_category": it["expect_category"], "actual_category": d.category.value,
                     "reason_code": d.reason_code, "passed": ok})
    groups = {g: [r for r in rows if r["id"].startswith(g)] for g in ("r", "c")}
    result = {
        "label": f"SYNTHETIC routing regression ({args.label}); deterministic router, no LLM",
        "generated_at": isoformat_utc(utc_now()), "dataset": Path(args.dataset).name,
        "summary": {"total": len(rows), "passed": sum(r["passed"] for r in rows),
                    "refusal_cases": {"n": len(groups["r"]),
                                      "passed": sum(r["passed"] for r in groups["r"])},
                    "controls": {"n": len(groups["c"]),
                                 "passed": sum(r["passed"] for r in groups["c"])}},
        "items": rows}
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result["summary"]))
    print("FAILURES:", [r["id"] for r in rows if not r["passed"]])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
