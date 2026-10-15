#!/usr/bin/env bash
# The import-linter pre-commit hook: the architecture contracts in
# backend/pyproject.toml (`[tool.importlinter]`), above all that the domain
# layer stays framework-free.
#
# import-linter resolves its configuration relative to the working directory and
# discovers packages relative to that too, so it has to run from `backend/` —
# which is also where CI and `make contracts` run it. A pre-commit hook always
# runs from the repository root, hence this wrapper.
#
# The contracts read the whole import graph rather than the staged files, so the
# hook passes no filenames and runs once per commit.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LINT_IMPORTS="$REPO_ROOT/backend/.venv/bin/lint-imports"

if [[ ! -x "$LINT_IMPORTS" ]]; then
  echo "import-linter is not installed: $LINT_IMPORTS is missing." >&2
  echo "run: bash scripts/bootstrap.sh   (or: cd backend && uv sync --all-groups)" >&2
  exit 1
fi

cd "$REPO_ROOT/backend"
exec "$LINT_IMPORTS" "$@"
