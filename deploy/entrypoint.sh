#!/bin/sh
# Container entrypoint (Phase 10). Idempotent and non-destructive:
#  1. seed the persistent volume ONLY where files are missing (never overwrites an existing DB),
#  2. apply checksummed migrations (repeatable; no-op when already at the latest version),
#  3. start supercronic (weekly scheduler tick) in the background,
#  4. run Streamlit in the foreground on the platform port.
set -eu
APP=/app
DATA="${RUNTIME_DATA_DIR:-/data}"
SEED="$APP/deploy/seed"
mkdir -p "$DATA/demo" "$DATA/sources"

# Demo-only reset: setting DEMO_RESET_ID to a NEW value re-seeds the isolated demonstration DB on
# the next start (the previous file is kept as a timestamped backup). It never touches any other
# database: DATABASE_URL in this image always points at the demonstration DB below.
if [ -n "${DEMO_RESET_ID:-}" ] && [ "$(cat "$DATA/demo/.reset_id" 2>/dev/null || true)" != "$DEMO_RESET_ID" ]; then
  if [ -e "$DATA/demo/phase9_demo.db" ]; then
    mv "$DATA/demo/phase9_demo.db" "$DATA/demo/phase9_demo.db.before-reset-$(date -u +%Y%m%dT%H%M%SZ)"
  fi
  printf '%s' "$DEMO_RESET_ID" > "$DATA/demo/.reset_id"
  echo '{"event":"deploy.demo_reset","demo_db":"reseeded"}'
fi

[ -e "$DATA/index" ] || cp -R "$SEED/index" "$DATA/index"
[ -e "$DATA/sources/snapshots" ] || cp -R "$SEED/sources/snapshots" "$DATA/sources/snapshots"
if [ ! -e "$DATA/demo/phase9_demo.db" ]; then
  cp "$SEED/demo/phase9_demo.db" "$DATA/demo/phase9_demo.db"
  echo '{"event":"deploy.seed","demo_db":"copied"}'
fi
[ -e "$DATA/demo/phase9_demo.db.demo.json" ] || \
  cp "$SEED/demo/phase9_demo.db.demo.json" "$DATA/demo/phase9_demo.db.demo.json"
# Embedding model is baked into the image; link it into the runtime model cache.
[ -e "$DATA/models" ] || ln -s "${MODEL_SEED_DIR:-/opt/models}" "$DATA/models"

cd "$APP"
python -m groww_capstone.jobs.init_db

# Phase 11: versioned, non-destructive corpus + index migration for the EXISTING volume (seeding
# above never overwrites, so a new image alone cannot update the corpus). Additive and pinned:
# fetches the plan's official pages (robots.txt honoured), stores only content whose hash equals
# the evaluated pin, rebuilds + verifies the index, restores the previous index on any failure, and
# is a no-op once applied. It runs before Streamlit so two embedding models never share memory.
# A failure never blocks startup: the app keeps serving the previous, consistent index.
timeout 240 python -m groww_capstone.jobs.corpus_migrate apply || \
  echo '{"event":"deploy.corpus_migration","result":"not_applied_previous_index_kept"}'

supercronic -quiet "$APP/deploy/scheduler/crontab" &

exec python -m streamlit run app/streamlit_app.py \
  --server.port="${PORT:-8501}" --server.address=0.0.0.0 --server.headless=true \
  --server.maxUploadSize=5 --server.enableXsrfProtection=true --server.enableCORS=true \
  --browser.gatherUsageStats=false
