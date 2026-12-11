"""Question-frequency analysis CLI (Phase 6, direction A). Offline: no network, no credentials.

    python -m groww_capstone.jobs.questions analyse --week 2026-W50 [--include-synthetic] [--store]
    python -m groww_capstone.jobs.questions groups --week 2026-W50 [--include-synthetic] [--triggered]
    python -m groww_capstone.jobs.questions show --analysis-id qfa_...

``analyse`` groups the eligible occurrences of one explicit Asia/Kolkata ISO week with the existing
FastEmbed BGE model (local cache only) and prints counts, triggers and opaque occurrence IDs;
``--store`` persists the analysis (append-only, idempotent). ``--include-synthetic`` is the
labelled DEMONSTRATION mode — synthetic fixtures are never counted otherwise. ``groups`` prints the
latest stored analysis of the week.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from groww_capstone.config import load_settings
from groww_capstone.errors import AppError
from groww_capstone.feedback.integration_views import analysis_view
from groww_capstone.feedback.runtime import build_question_service
from groww_capstone.investor.runtime import load_knowledge
from groww_capstone.jobs.index import default_embedder
from groww_capstone.logging import configure_logging
from groww_capstone.storage.factory import open_storage


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def run(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("analyse", "groups"):
        p = sub.add_parser(name)
        p.add_argument("--week", required=True, help="Asia/Kolkata ISO week, e.g. 2026-W50")
        p.add_argument("--include-synthetic", action="store_true",
                       help="DEMONSTRATION mode: count synthetic question fixtures (labelled)")
        if name == "analyse":
            p.add_argument("--store", action="store_true", help="persist the analysis")
        else:
            p.add_argument("--triggered", action="store_true", help="only groups with >= 5")
    sub.add_parser("show").add_argument("--analysis-id", required=True)
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        storage = open_storage(settings)
        try:
            if args.cmd == "analyse":
                knowledge = load_knowledge(settings, lambda: default_embedder(settings))
                svc = build_question_service(storage, lambda: default_embedder(settings),
                                             knowledge)
                a = (svc.analyse_and_store if args.store else svc.analyse)(
                    args.week, args.include_synthetic)
                _print({"analysis_id": a.analysis_id, "stored": bool(args.store),
                        "iso_week": a.iso_week,
                        "data_label": ("SYNTHETIC demonstration" if args.include_synthetic
                                       else "investor questions (synthetic excluded)"),
                        "eligible_occurrences": a.eligible_count, "threshold": a.threshold,
                        "similarity_threshold": a.similarity_threshold, "embedder": a.embedder,
                        "groups": [{**g.summary(), "confidence": g.confidence}
                                   for g in a.groups]})
            elif args.cmd == "groups":
                row = storage.question_frequency.latest_analysis(args.week, args.include_synthetic)
                if row is None:
                    _print({"iso_week": args.week, "analysis": None,
                            "note": "no stored analysis; run `analyse --store` or a weekly run"})
                    return 0
                view = analysis_view(storage, row["analysis_id"]) or {}
                if args.triggered:
                    view["groups"] = [g for g in view.get("groups", []) if g["triggered"]]
                _print(view)
            elif args.cmd == "show":
                view = analysis_view(storage, args.analysis_id)
                if view is None:
                    _print({"error": "not_found"})
                    return 3
                _print(view)
        finally:
            storage.close()
        return 0
    except AppError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
