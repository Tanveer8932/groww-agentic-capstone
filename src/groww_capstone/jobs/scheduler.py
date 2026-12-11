"""Weekly scheduler entry point (Phase 9). Invoked by an EXTERNAL trigger; never self-schedules.

    python -m groww_capstone.jobs.scheduler tick                  # the scheduled entry point
    python -m groww_capstone.jobs.scheduler tick --week 2026-W49 --trigger manual   # backfill
    python -m groww_capstone.jobs.scheduler status                # config + persisted evidence
    python -m groww_capstone.jobs.scheduler next [--now 2026-12-14T03:30:00Z]

``tick`` resolves the latest due slot (default Monday 09:00 Asia/Kolkata), targets the previous
complete IST ISO week, claims it once (duplicates are recorded and refused), validates live-data
freshness and runs the existing weekly workflow up to the human approval gate. It uses the same
runtime database as the dashboard (``DATABASE_URL`` / ``RUNTIME_DATA_DIR``). It never approves,
authorizes or executes an external action.

Exit codes: 0 for every honest outcome (awaiting_approval, insufficient_data, blocked, or a refused
duplicate), 4 when the slot failed, 2 for invalid configuration or arguments.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from typing import Any

from groww_capstone.config import load_settings
from groww_capstone.errors import AppError
from groww_capstone.logging import configure_logging
from groww_capstone.models.enums import DatasetKind
from groww_capstone.scheduling.weekly import (
    WeeklySchedule,
    WeeklyScheduler,
    previous_complete_week,
    scheduler_status,
)
from groww_capstone.storage.factory import open_storage
from groww_capstone.timeutils import isoformat_utc, parse_utc, utc_now


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def run(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("tick")
    p.add_argument("--week", help="explicit complete ISO week (backfill); default: previous week")
    p.add_argument("--trigger", default="scheduler", choices=["scheduler", "manual"])
    sub.add_parser("status")
    p = sub.add_parser("next")
    p.add_argument("--now", help="UTC instant, e.g. 2026-12-14T03:30:00Z (default: now)")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        if args.cmd == "next":
            now = parse_utc(args.now) if args.now else utc_now()
            sched = WeeklySchedule.from_settings(settings)
            nxt = sched.next_slot(now)
            _print({"schedule": sched.spec, "now_utc": isoformat_utc(now),
                    "latest_due_slot_utc": isoformat_utc(sched.latest_slot(now)),
                    "latest_due_target_week": previous_complete_week(sched.latest_slot(now)),
                    "computed_next_slot_utc": isoformat_utc(nxt),
                    "computed_next_target_week": previous_complete_week(nxt),
                    "note": "computed from configuration; not evidence of a configured trigger"})
            return 0
        storage = open_storage(settings)
        try:
            if args.cmd == "status":
                _print(scheduler_status(storage, settings))
                return 0

            def factory():  # heavy imports (index, embedder) only when a slot is claimed
                from groww_capstone.feedback.runtime import build_weekly_service
                from groww_capstone.jobs.index import default_embedder

                return build_weekly_service(settings, storage, lambda: default_embedder(settings))

            scheduler = WeeklyScheduler.from_settings(settings, storage, factory)
            out = scheduler.tick(trigger_source=args.trigger, iso_week=args.week,
                                 mode=DatasetKind.LIVE)
            _print({"ok": out.status != "failed", **out.as_dict(),
                    "invoked_at_utc": isoformat_utc(datetime.now().astimezone())})
            return 4 if out.status == "failed" else 0
        finally:
            storage.close()
    except AppError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
