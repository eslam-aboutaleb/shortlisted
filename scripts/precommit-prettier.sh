#!/usr/bin/env bash
# The prettier pre-commit hook.
#
# Runs the project's pinned prettier (frontend/node_modules) so the hook and
# `pnpm format` can never disagree about the version. Node is resolved the same
# way scripts/bootstrap.sh resolves it: Homebrew's node is keg-only on Apple
# Silicon and is usually not on PATH, so the hook has to look for it rather than
# assume `node` exists.
#
# Formatting hooks must modify files, not merely report: prettier rewrites the
# staged files and this exits non-zero when anything changed, which is what makes
# `git add` again the right next step.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PRETTIER="$REPO_ROOT/frontend/node_modules/.bin/prettier"
BREW_BIN="/opt/homebrew/bin/brew"

if [[ ! -x "$PRETTIER" ]]; then
  echo "prettier is not installed: $PRETTIER is missing." >&2
  echo "run: bash scripts/bootstrap.sh   (or: cd frontend && pnpm install)" >&2
  exit 1
fi

# Resolve node, preferring an already-exported one.
resolve_node_dir() {
  local candidates=() dir
  command -v node >/dev/null 2>&1 && candidates+=("$(command -v node)")
  candidates+=(
    "$("$BREW_BIN" --prefix 2>/dev/null || true)/opt/node@22/bin/node"
    "$HOME/.nvm/versions/node"/v22.*/bin/node
  )
  for node_bin in "${candidates[@]}"; do
    [[ -x "$node_bin" ]] || continue
    dir="$(dirname "$node_bin")"
    if [[ -x "$dir/npm" || -x "$dir/corepack" || -x "$dir/pnpm" ]]; then
      echo "$dir"
      return 0
    fi
  done
  return 1
}

NODE_DIR="$(resolve_node_dir || true)"
[[ -n "$NODE_DIR" ]] && export PATH="$NODE_DIR:$PATH"

cd "$REPO_ROOT"

# `--list-different` exits non-zero when a file was rewritten, which is the
# signal the hook needs; `--ignore-path` is explicit because pre-commit always
# runs from the repository root, never from `frontend/`, so frontend/.prettierignore
# would otherwise be invisible.
"$PRETTIER" \
  --config frontend/.prettierrc.json \
  --ignore-path frontend/.prettierignore \
  --write \
  --list-different \
  "$@"
