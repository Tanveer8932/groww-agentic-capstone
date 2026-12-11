"""Phase 6 question-grouping evaluation on labelled SYNTHETIC question pairs (offline).

    .venv\\Scripts\\python eval\\run_question_grouping_eval.py --dataset eval/datasets/question_pairs_v1.yaml \\
        --out eval/results/phase6_grouping_dev_v1.json [--calibrate]

Each question is classified by the real orchestrator (deterministic, registered schemes) to get its
topic, facet, scheme and plan; a pair is *grouped* when both questions fall in the same exact
partition AND (their normalised text is identical OR the BGE cosine similarity of the masked texts
is >= the partition threshold). Questions the orchestrator does not route as factual and supported
are not frequency-eligible and therefore never grouped.

``--calibrate`` additionally reports the similarity of every same-partition pair and the threshold
range that separates them (development set only — never calibrate on the holdout).
Results files are never overwritten (``--out`` must not exist).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from groww_capstone.config import load_settings
from groww_capstone.feedback.question_frequency import (
    BGE_SIMILARITY_THRESHOLD,
    GENERAL_PARTITION_THRESHOLD,
    GROUPING_VERSION,
    compatible,
    normalize,
    qualifiers,
)
from groww_capstone.investor.orchestrator import orchestrate
from groww_capstone.investor.models import InvestorRoute
from groww_capstone.jobs.index import default_embedder
from groww_capstone.knowledge.source_registry import default_registry_path, load_registry
from groww_capstone.privacy.guards import guard_investor_question
from groww_capstone.storage.question_frequency import EXCLUDED_ROUTES, FACTUAL_CATEGORIES


def classify(q: str, registry: Any) -> dict[str, Any]:
    d = orchestrate(guard_investor_question(q), registry, knowledge_available=True)
    eligible = d.category in FACTUAL_CATEGORIES and d.route.value not in EXCLUDED_ROUTES and (
        d.route is not InvestorRoute.UNSUPPORTED)
    scheme = registry.scheme(d.scheme_id) if d.scheme_id else None
    names = [scheme.display_name, *scheme.aliases] if scheme else []
    return {"eligible": eligible, "partition": (d.topic.value, d.facet, d.scheme_id or "general",
                                                d.plan.value if d.plan else "unspecified"),
            "names": names, "route": d.route.value, "category": d.category}


def evaluate(path: Path, calibrate: bool) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    settings = load_settings()
    registry = load_registry(default_registry_path())
    embedder = default_embedder(settings)
    rows = []
    for p in data["pairs"]:
        a, b = classify(p["a"], registry), classify(p["b"], registry)
        na, nb = normalize(p["a"], a["names"]), normalize(p["b"], b["names"])
        va, vb = embedder.embed_passages([na, nb])
        sim = float(np.dot(va, vb))
        same_partition = a["eligible"] and b["eligible"] and a["partition"] == b["partition"]
        tau = GENERAL_PARTITION_THRESHOLD if a["partition"][0] == "general" else (
            BGE_SIMILARITY_THRESHOLD)
        qa, qb = qualifiers(p["a"]), qualifiers(p["b"])
        grouped = same_partition and compatible(na, nb, qa, qb, sim, tau)
        expected = p["label"] == "same"
        rows.append({"id": p["id"], "label": p["label"], "grouped": grouped,
                     "correct": grouped == expected, "same_partition": same_partition,
                     "similarity": round(sim, 4), "exact_normalized": na == nb,
                     "qualifiers_equal": qa == qb,
                     "partition_a": "|".join(a["partition"]), "partition_b": "|".join(b["partition"]),
                     "eligible": [a["eligible"], b["eligible"]]})
    pos = [r for r in rows if r["label"] == "same"]
    neg = [r for r in rows if r["label"] == "different"]
    out: dict[str, Any] = {
        "dataset": str(path.as_posix()), "dataset_kind": data.get("kind"),
        "label": "SYNTHETIC questions; offline; BGE " + embedder.name,
        "grouping_version": GROUPING_VERSION, "threshold": BGE_SIMILARITY_THRESHOLD,
        "general_partition_threshold": GENERAL_PARTITION_THRESHOLD,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "pairs": len(rows), "positives": len(pos), "negatives": len(neg),
        "true_positive": sum(r["grouped"] for r in pos),
        "incorrect_splits": sum(not r["grouped"] for r in pos),
        "true_negative": sum(not r["grouped"] for r in neg),
        "incorrect_merges": sum(r["grouped"] for r in neg),
        "accuracy": round(sum(r["correct"] for r in rows) / len(rows), 4) if rows else None,
        "rows": rows,
    }
    if calibrate:
        sp_pos = sorted(r["similarity"] for r in pos
                        if r["same_partition"] and not r["exact_normalized"])
        sp_neg = sorted(r["similarity"] for r in neg
                        if r["same_partition"] and r["qualifiers_equal"])
        out["calibration"] = {
            "same_partition_positive_similarities": sp_pos,
            "same_partition_negative_similarities": sp_neg,
            "min_positive": sp_pos[0] if sp_pos else None,
            "max_negative": sp_neg[-1] if sp_neg else None,
            "separable": bool(sp_pos and sp_neg and sp_pos[0] > sp_neg[-1]),
        }
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", required=True, type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--calibrate", action="store_true")
    args = ap.parse_args(argv)
    res = evaluate(args.dataset, args.calibrate)
    summary = {k: v for k, v in res.items() if k != "rows"}
    print(json.dumps(summary, indent=2))
    for r in res["rows"]:
        flag = "OK " if r["correct"] else "ERR"
        print(f"{flag} {r['id']} {r['label']:9s} grouped={r['grouped']!s:5s} sim={r['similarity']:.4f} "
              f"same_partition={r['same_partition']} {r['partition_a']} / {r['partition_b']}")
    if args.out:
        if args.out.exists():
            print("refusing to overwrite an existing results file", file=sys.stderr)
            return 2
        args.out.write_text(json.dumps(res, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
