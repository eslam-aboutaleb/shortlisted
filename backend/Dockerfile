# syntax=docker/dockerfile:1
# ---------------------------------------------------------------------------
# Backend image, two stages:
#
#   builder - installs the exact dependency tree from uv.lock into a venv. Only
#             the manifests are copied first, so this layer stays cached until
#             uv.lock changes, and the uv archive sits on a BuildKit cache mount
#             so an unrelated rebuild skips the downloads entirely.
#   runtime - slim Python, non-root, with only the venv + app/ + alembic.ini.
#             `app` is a package root at /app, so uvicorn, celery and alembic
#             all run from /app with no install step at boot.
#
# Python 3.12 is pinned twice over: `backend/pyproject.toml`
# (requires-python ">=3.12,<3.13") and `backend/uv.lock` ("==3.12.*"). Both
# stages therefore use the same base image - the venv the builder produces is
# only valid for the interpreter it was built with.
#
# What this image deliberately does NOT contain:
#   * dev dependencies - ruff, mypy, pytest, testcontainers (`uv sync --no-dev`);
#   * the sibling tests/ tree - it lives outside this build context;
#   * Playwright browsers - hundreds of megabytes, and only the browser-touching
#     runs need them (autofill/fill_application and submission, and PDF rendering).
#     A `browser` stage below installs them on demand; build that stage with
#     `--target browser` or `BACKEND_BUILD_TARGET=browser` in docker compose.
#
# Commands (WORKDIR /app, the venv is on PATH). `make <target>` is the host
# equivalent:
#   api          uvicorn app.interfaces.api.app:create_app --factory   (dev-api)
#   worker       celery -A app.infrastructure.queue.celery_app:celery_app worker   (dev-worker)
#   beat         celery -A app.infrastructure.queue.celery_app:celery_app beat   (dev-beat)
#   migrations   alembic upgrade head   (migrate)
# ---------------------------------------------------------------------------

# --- builder ----------------------------------------------------------------
FROM python:3.12-slim-bookworm AS builder

# uv is the package manager this repo is built on (Makefile:8,
# scripts/bootstrap.sh). Pinned, never "latest": uv.lock is read by the
# version that wrote it.
ARG UV_VERSION=0.12.22
RUN pip install --no-cache-dir "uv==${UV_VERSION}"

# The venv must be self-contained, so the base interpreter is copied in rather
# than symlinked, and bytecode is compiled once here instead of at boot (the
# runtime stage is read-only for the app user).
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app

# Manifests only: this layer invalidates when uv.lock changes, not on every
# source edit. `--no-install-project` keeps the app wheel out of it, so editing
# app/ never re-resolves a single dependency.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,id=uv-archive,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# Now the source tree. The second sync builds the app wheel (hatchling, pure
# Python, seconds) and links the dependencies cached by the layer above.
# .dockerignore keeps .venv, caches, var/ and .env out of this copy.
COPY . .
RUN --mount=type=cache,id=uv-archive,target=/root/.cache/uv \
    uv sync --frozen --no-dev

# --- runtime ----------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime

# curl backs the healthcheck. The frontend image uses wget because it is
# nginx:alpine; this base is debian-slim, where curl is the smaller fit.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# Non-root: the API holds candidate data and drives a browser, so the process
# must not be root. A fixed uid/gid keeps a mounted var/ writable no matter
# which user the volume was created by.
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --home-dir /home/app --create-home \
               --shell /usr/sbin/nologin app

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/app/.venv/bin:/usr/local/bin:$PATH \
    APP_SERVER__HOST=0.0.0.0 \
    APP_SERVER__PORT=8000

# The image binds every interface: 127.0.0.1 inside a container is the container
# itself, so a published port would reach nothing. The app still refuses a
# non-loopback bind unless APP_SERVER__ALLOW_REMOTE_BIND=true is set explicitly
# (app/config/settings.py:98) - docker-compose.yml sets it, with the reason.
# Leave it unset here so a bare `docker run` cannot silently expose the API.

# The venv, the app package and alembic's config, all taken from the builder so
# what is shipped is exactly what `uv sync` resolved. alembic.ini must sit next
# to `app/`: its script_location is relative and prepend_sys_path is ".".
COPY --from=builder --chown=app:app /app/.venv /app/.venv
COPY --from=builder --chown=app:app /app/app /app/app
COPY --from=builder --chown=app:app /app/alembic.ini /app/alembic.ini

# Where the app writes candidate data: APP_STORAGE__LOCAL_ROOT defaults to
# var/storage and the browser profile to var/browser (both created on demand).
# Pre-created and owned by the runtime user so a non-root process can make its
# subdirectories, and so a volume mounted here behaves.
RUN mkdir -p var && chown -R app:app var

USER app

EXPOSE 8000

# /api/health is the liveness probe: cheap, unauthenticated and dependency-free
# (app/interfaces/api/routers/health.py:78). /api/health/ready is the one that
# needs Postgres and Redis and would report a starting container as degraded.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${APP_SERVER__PORT:-8000}/api/health" || exit 1

# `--factory` because the ASGI target is an application factory - identical to
# `make dev-api` (Makefile:157). Exec form, no shell, so SIGTERM reaches
# uvicorn and the lifespan shutdown actually runs.
CMD ["uvicorn", "app.interfaces.api.app:create_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8000"]

# --- browser -----------------------------------------------------------------
# Optional stage that adds Playwright Chromium, for the fill_application /
# autofill path that drives a real ATS page and the submission path that
# verifies form state. The base product image (runtime) ships without it by
# design: the binary is hundreds of megabytes and the CLI, submission, and PDF
# render paths are the only consumers. Build this stage with
# `docker build --target browser` or set `BACKEND_BUILD_TARGET=browser` in
# docker compose.
#
# `--with-deps` installs the OS libraries Chromium needs via apt, so this step
# runs as root — before the non-root switch at the end. PLAYWRIGHT_BROWSERS_PATH
# is pinned to the default the Python library resolves at runtime
# ($HOME/.cache/ms-playwright for the app user), so the binary lands where the
# code looks for it without a runtime env var. The directory is chowned back to
# the app user before the switch.
FROM runtime AS browser

USER root

ENV PLAYWRIGHT_BROWSERS_PATH=/home/app/.cache/ms-playwright
RUN mkdir -p /home/app/.cache/ms-playwright \
    && /app/.venv/bin/python -m playwright install --with-deps chromium \
    && chown -R app:app /home/app/.cache/ms-playwright

USER app
