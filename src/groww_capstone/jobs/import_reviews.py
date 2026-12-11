"""Import a review CSV safely.

    python -m groww_capstone.jobs.import_reviews --csv PATH --dataset historical [--label NAME]

Prints only the aggregate import summary (counts, date range, reason codes). Never prints review
text. ``--dataset historical`` labels every imported row and the summary as historical data.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from groww_capstone.config import load_settings
from groww_capstone.errors import AppError
from groww_capstone.feedback.ingestion import import_reviews_csv
from groww_capstone.logging import configure_logging
from groww_capstone.models.enums import DatasetKind
from groww_capstone.storage.factory import open_storage


def _utf8_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", required=True, type=Path, help="explicit path to the CSV file")
    parser.add_argument("--dataset", required=True, choices=[k.value for k in DatasetKind])
    parser.add_argument("--label", default="play-store-csv", help="short source label")
    args = parser.parse_args(argv)
    _utf8_stdout()
    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        storage = open_storage(settings)
        try:
            result = import_reviews_csv(
                args.csv,
                storage=storage,
                dataset_kind=DatasetKind(args.dataset),
                source_label=args.label,
                live_max_age_days=settings.live_data_max_age_days,
            )
        finally:
            storage.close()
    except AppError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    print(json.dumps({"ok": True, "summary": result.model_dump(mode="json")}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
