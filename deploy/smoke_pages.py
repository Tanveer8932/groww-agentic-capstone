"""Deployment page smoke test (Phase 10): drive the real application shell inside the container.

Usage (inside the running container; the password is read from the environment, never printed)::

    GROWW_OPERATOR_PASSWORD=... python deploy/smoke_pages.py --operator <id>

Checks the access gate (no data before sign-in, wrong password refused), signs in, then renders all
eight pages against the configured database and real index and reports, per page: exceptions,
error/warning counts, metrics, and page-specific markers. Read-only: it submits nothing, approves
nothing and executes nothing. Output: JSON with counts and booleans only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SHELL = Path(__file__).resolve().parents[1] / "app" / "streamlit_app.py"
PAGES = ["views/overview.py", "views/investor_queue.py", "views/weekly_pulse.py",
         "views/canonical_library.py", "views/approval_center.py", "views/official_sources.py",
         "views/evaluations.py", "views/settings.py"]
MARKERS = {
    "views/evaluations.py": ["Phase 9", "claim"],
    "views/approval_center.py": ["Signed in as", "ledger"],
    "views/official_sources.py": ["reconstructed"],
    "views/settings.py": ["dry_run"],
    "views/overview.py": ["DEMONSTRATION"],
}


def _text(at) -> str:  # type: ignore[no-untyped-def]
    parts: list[str] = []
    for group in ("title", "subheader", "header", "markdown", "caption", "info", "warning",
                  "error", "success", "exception", "code", "text"):
        parts += [str(e.value) for e in getattr(at, group)]
    parts += [f"{m.label} {m.value}" for m in at.metric]
    parts += [str(t.label) for t in at.tabs] + [str(b.label) for b in at.button]
    try:
        parts += [e.value.to_string() for e in at.dataframe]
    except Exception:  # noqa: BLE001 - dataframe rendering is optional for the smoke
        pass
    return "\n".join(parts)


def main() -> int:
    from streamlit.testing.v1 import AppTest

    ap = argparse.ArgumentParser()
    ap.add_argument("--operator", required=True)
    args = ap.parse_args()
    pw = os.environ.get("GROWW_OPERATOR_PASSWORD", "")
    report: dict[str, object] = {}

    at = AppTest.from_file(str(SHELL), default_timeout=300).run()
    gate = _text(at)
    report["gate_shown_before_sign_in"] = "Access is restricted" in gate
    report["metrics_before_sign_in"] = len(at.metric)
    at.text_input[0].input(args.operator)
    at.text_input[1].input("definitely-wrong-password")
    at.button[0].click().run()
    report["wrong_password_refused"] = "Access is restricted" in _text(at) and len(at.metric) == 0
    at.text_input[0].input(args.operator)
    at.text_input[1].input(pw)
    at.button[0].click().run()
    report["signed_in"] = "Access is restricted" not in _text(at) and not at.exception

    pages: dict[str, object] = {}
    for page in PAGES:
        at.switch_page(page).run()
        text = _text(at)
        pages[page] = {
            "exceptions": len(at.exception),
            "errors": len(at.error),
            "warnings": len(at.warning),
            "metrics": len(at.metric),
            "markers": {m: (m.lower() in text.lower()) for m in MARKERS.get(page, [])},
            "password_leaked": bool(pw) and pw in text,
        }
    report["pages"] = pages
    report["all_pages_without_exceptions"] = all(p["exceptions"] == 0 for p in pages.values())
    print(json.dumps(report, indent=2))
    return 0 if report["signed_in"] and report["all_pages_without_exceptions"] else 1


if __name__ == "__main__":
    sys.exit(main())
