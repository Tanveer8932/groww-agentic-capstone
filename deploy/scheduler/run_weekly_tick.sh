#!/bin/sh
# Weekly scheduler tick (Phase 9). Runs inside the dashboard container so it shares the SQLite
# volume (RUNTIME_DATA_DIR / DATABASE_URL). Never approves, authorizes or sends anything.
set -eu
cd "$(dirname "$0")/../.."
exec python -m groww_capstone.jobs.scheduler tick --trigger scheduler
