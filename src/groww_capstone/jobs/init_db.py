"""Create or migrate the runtime database: ``python -m groww_capstone.jobs.init_db``."""

from __future__ import annotations

import json
import sys

from groww_capstone.config import load_settings
from groww_capstone.errors import AppError
from groww_capstone.logging import configure_logging
from groww_capstone.storage.factory import open_storage


def _utf8_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")


def main() -> int:
    _utf8_stdout()
    try:
        settings = load_settings()
        configure_logging(settings.log_level)
        storage = open_storage(settings)
        version = storage.db.schema_version()
        storage.close()
    except AppError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    print(
        json.dumps(
            {
                "ok": True,
                "schema_version": version,
                "database_backend": "sqlite",
                "runtime_dir_in_onedrive": settings.runtime_dir_in_onedrive,
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
