# Groww Support Intelligence — single-container deployment (Phase 10).
#
# One service: the Streamlit dashboard (foreground) + supercronic running the weekly scheduler tick
# (background). Both use the same persistent volume mounted at /data (SQLite DB, index, snapshots),
# so the scheduler and dashboard share durable storage. See deploy/README.md.
FROM python:3.12.10-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    APP_ENV=production \
    APP_ACCESS_MODE=operator \
    EXTERNAL_ACTION_MODE=dry_run \
    RAG_USE_LLM=false \
    WEEKLY_USE_LLM=false \
    WEEKLY_SCHEDULE_PLATFORM=container_cron \
    RUNTIME_DATA_DIR=/data \
    DATABASE_URL=sqlite:////data/demo/phase9_demo.db \
    MODEL_SEED_DIR=/opt/models

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates tini \
 && rm -rf /var/lib/apt/lists/*

# supercronic v0.2.51 (2026-10-21); sha256 from the GitHub release asset digest.
ARG SUPERCRONIC_URL=https://github.com/aptible/supercronic/releases/download/v0.2.51/supercronic-linux-amd64
ARG SUPERCRONIC_SHA256=cc232108374e8e2b537045f2d5eaa1229f619db314c3ba6a14d38b35dc0aa123
RUN curl -fsSLo /usr/local/bin/supercronic "$SUPERCRONIC_URL" \
 && echo "$SUPERCRONIC_SHA256  /usr/local/bin/supercronic" | sha256sum -c - \
 && chmod +x /usr/local/bin/supercronic

# Runs as root: Railway volumes mount root-owned at /data (no RAILWAY_RUN_UID juggling).
WORKDIR /app

# Dependencies first (cached layer); versions constrained to the tested local environment.
COPY pyproject.toml README.md ./
COPY deploy/constraints.txt deploy/constraints.txt
RUN mkdir -p src/groww_capstone && touch src/groww_capstone/__init__.py \
 && pip install --timeout 120 --retries 8 -c deploy/constraints.txt -e ".[rag]"

# Bake the embedding model into the image (never downloaded at startup).
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/opt/models')" \
 && chmod -R a+rX /opt/models

COPY src ./src
COPY app ./app
COPY .streamlit ./.streamlit
COPY sources/registry.yaml sources/registry.yaml
COPY eval ./eval
COPY deploy ./deploy
RUN chmod +x deploy/entrypoint.sh deploy/scheduler/run_weekly_tick.sh \
 && mkdir -p /data

EXPOSE 8501
HEALTHCHECK --interval=60s --timeout=10s --start-period=90s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${PORT:-8501}/_stcore/health" || exit 1
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/app/deploy/entrypoint.sh"]
