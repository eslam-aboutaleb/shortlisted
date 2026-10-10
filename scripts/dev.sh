#!/usr/bin/env bash
# Run API + worker + scheduled discovery + frontend for local development.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$REPO_ROOT/backend/.venv"
NODE_DIR="$(dirname "$(bash "$REPO_ROOT/scripts/bootstrap.sh" --check 2>/dev/null | true; command -v node || true)")"
BREW_BIN="/opt/homebrew/bin/brew"
[[ -x "$BREW_BIN" ]] && export PATH="$BREW_BIN:$PATH"

pids=()
cleanup() {
  printf '\nshutting down\n'
  for pid in "${pids[@]:-}"; do
    [[ -n "$pid" ]] && kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

if ! docker compose version >/dev/null 2>&1; then
  echo "docker compose unavailable; start Docker Desktop first (make up)" >&2
  exit 1
fi

echo "==> starting PostgreSQL and Redis"
docker compose up -d postgres redis
echo "==> waiting for postgres"
for _ in $(seq 1 60); do
  if docker compose exec -T postgres pg_isready -U "${POSTGRES_USER:-jobagent}" -d "${POSTGRES_DB:-jobagent}" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

echo "==> applying migrations"
(cd "$REPO_ROOT/backend" && .venv/bin/alembic upgrade head)

echo "==> api       http://127.0.0.1:8000  (docs at /docs)"
(cd "$REPO_ROOT/backend" && .venv/bin/uvicorn app.interfaces.api.app:create_app --factory --reload --host 127.0.0.1 --port 8000) &
pids+=($!)

echo "==> worker    celery"
(cd "$REPO_ROOT/backend" && .venv/bin/celery -A app.infrastructure.queue.celery_app:celery_app worker --loglevel=info) &
pids+=($!)

echo "==> scheduler celery beat (discovery cadence from APP_QUEUE__DISCOVERY_CRON)"
(cd "$REPO_ROOT/backend" && .venv/bin/celery -A app.infrastructure.queue.celery_app:celery_app beat --loglevel=info) &
pids+=($!)

echo "==> frontend  http://localhost:5173"
(cd "$REPO_ROOT/frontend" && pnpm dev) &
pids+=($!)

wait
