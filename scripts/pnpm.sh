#!/usr/bin/env bash
# Use the repository's package manager without changing global installations.
set -euo pipefail
node_bin="$(command -v node || true)"
if [[ -x /opt/homebrew/opt/node@22/bin/node ]]; then
  node_bin=/opt/homebrew/opt/node@22/bin/node
fi
if [[ -z "$node_bin" ]] || [[ "$("$node_bin" --version)" != v22.* ]]; then
  echo 'Shortlisted requires Node 22. Run bash scripts/bootstrap.sh first.' >&2
  exit 1
fi
export PATH="$(dirname "$node_bin"):$PATH"
if command -v corepack >/dev/null 2>&1; then
  exec corepack pnpm@12.8.1 "$@"
fi
exec npx --yes --package=pnpm@12.8.1 pnpm "$@"
