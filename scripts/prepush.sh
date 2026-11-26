#!/usr/bin/env bash
#
# Local pre-push gate: the checks CI runs, run before they run on a PR.
# Modelled on Resume-Matcher's .githooks/pre-push (srbhr/Resume-Matcher).
#
# Fast tier (default) - the checks that answer in seconds to a minute:
#   1. ruff check + ruff format --check          (backend and tests)
#   2. mypy --strict                              (backend)
#   3. lint-imports                               (architecture contracts)
#   4. make test-mcp                              (offline MCP contracts)
#   5. pre-commit run --all-files                 (the local gate CI mirrors)
#   6. pnpm typecheck + pnpm lint                 (frontend)
#
# Full tier (PREPUSH_FULL=1) - everything CI runs that needs services:
#   7. make test                                  (unit + integration; starts
#      testcontainers, so Docker must be running)
#   8. make test-browser                          (Playwright; needs xvfb-run)
#   9. pnpm test && pnpm build                    (frontend)
#
# Every check always runs, so one push shows ALL failures, not the first.
#
# Activate once per clone:   git config core.hooksPath .githooks
# Bypass intentionally:      git push --no-verify
# Disable entirely:          git config --unset core.hooksPath

set -uo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
status=0

printf '\n-- pre-push gate --------------------------------------------------\n'

run() {
  echo "> $1"
  shift
  if ! ( cd "$REPO_ROOT" && "$@" ); then
    echo "  x FAILED: $1" >&2
    status=1
  fi
}

# 1) ruff --------------------------------------------------------------------
run "backend  : ruff check + format" \
  backend/.venv/bin/ruff check --config backend/pyproject.toml backend tests
run "backend  : ruff format --check" \
  backend/.venv/bin/ruff format --check --config backend/pyproject.toml backend tests

# 2) mypy (configured by backend/pyproject.toml; runs from backend/) ----------
run "backend  : mypy --strict" \
  bash -c "cd '$REPO_ROOT/backend' && .venv/bin/mypy"

# 3) architecture contracts ---------------------------------------------------
run "backend  : lint-imports" \
  bash -c "cd '$REPO_ROOT/backend' && .venv/bin/lint-imports"

# 4) offline MCP contracts ----------------------------------------------------
run "backend  : make test-mcp" make test-mcp

# 5) pre-commit gate (the same gate CI runs) ----------------------------------
run "pre-commit: all files" backend/.venv/bin/pre-commit run --all-files

# 6) frontend typecheck + lint ------------------------------------------------
if command -v pnpm >/dev/null 2>&1; then
  run "frontend : pnpm typecheck" bash -c "cd '$REPO_ROOT/frontend' && pnpm typecheck"
  run "frontend : pnpm lint" bash -c "cd '$REPO_ROOT/frontend' && pnpm lint"
else
  echo "  ! pnpm not found - skipping frontend checks (hooks may run without nvm)" >&2
fi

if [ "${PREPUSH_FULL:-0}" = "1" ]; then
  run "backend  : make test (unit + integration; needs Docker)" make test
  if command -v xvfb-run >/dev/null 2>&1; then
    run "backend  : make test-browser" make test-browser
  else
    echo "  ! xvfb-run not found - skipping browser tests" >&2
    status=1
  fi
  if command -v pnpm >/dev/null 2>&1; then
    run "frontend : pnpm test" bash -c "cd '$REPO_ROOT/frontend' && pnpm test"
    run "frontend : pnpm build" bash -c "cd '$REPO_ROOT/frontend' && pnpm build"
  fi
else
  echo "  i fast tier only - PREPUSH_FULL=1 adds tests, browser and build"
fi

printf '---------------------------------------------------------------------\n'
if [ "$status" -ne 0 ]; then
  echo "x pre-push gate FAILED - push aborted. Fix the above, or bypass with: git push --no-verify" >&2
  exit 1
fi
echo "ok pre-push gate passed - pushing."
exit 0
