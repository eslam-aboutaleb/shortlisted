#!/usr/bin/env bash
# Toolchain bootstrap. Idempotent: safe to re-run on a configured machine.
#
#   bash scripts/bootstrap.sh          install what is missing, then install deps
#   bash scripts/bootstrap.sh --check  verify only; exit 1 with a readable list if broken
#
# Rationale (master plan §0): the system interpreter is Python 3.9, which cannot
# express the target syntax (`X | None`, Pydantic v2 idioms). Nothing else in
# this repo may be built against it, so this script is a hard gate.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$REPO_ROOT/backend/.venv"
BACKEND="$REPO_ROOT/backend"
FRONTEND="$REPO_ROOT/frontend"
BREW_BIN="/opt/homebrew/bin/brew"
# Docker Desktop ships its CLI inside the app bundle rather than on PATH.
DOCKER_APP_BIN="/Applications/Docker.app/Contents/Resources/bin"

PYTHON_VERSION="3.12"
NODE_MAJOR="22"
MIN_UV="0.5"

CHECK_ONLY=0
[[ "${1:-}" == "--check" ]] && CHECK_ONLY=1

RED=$'\033[31m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; BOLD=$'\033[1m'; OFF=$'\033[0m'
MISSING=()

info()  { printf '%s==>%s %s\n' "$BOLD" "$OFF" "$*"; }
ok()    { printf '  %sok%s   %s\n' "$GREEN" "$OFF" "$*"; }
warn()  { printf '  %swarn%s %s\n' "$YELLOW" "$OFF" "$*"; }
fail()  { printf '  %sfail%s %s\n' "$RED" "$OFF" "$*"; }
die()   { printf '%serror:%s %s\n' "$RED" "$OFF" "$*" >&2; exit 1; }

# Homebrew is present on this machine but not on the default PATH (Apple Silicon).
[[ -x "$BREW_BIN" ]] && export PATH="$BREW_BIN:$PATH"
[[ -d "$DOCKER_APP_BIN" ]] && export PATH="$DOCKER_APP_BIN:$PATH"

have() { command -v "$1" >/dev/null 2>&1; }

# --- resolution helpers ------------------------------------------------------

# `uv` is preferred; brew-installed or the standalone installer, in that order.
resolve_uv() {
  if [[ -x "$VENV/bin/uv" ]]; then echo "$VENV/bin/uv"; return 0; fi
  if have uv; then command -v uv; return 0; fi
  if [[ -x "$BREW_BIN" ]]; then
    local p
    p="$("$BREW_BIN" --prefix 2>/dev/null)/bin/uv"
    [[ -x "$p" ]] && { echo "$p"; return 0; }
  fi
  return 1
}

# Node 22 is keg-only under Homebrew, so it is not linked into PATH.
resolve_node() {
  local candidates=()
  have node && candidates+=("$(command -v node)")
  candidates+=(
    "$("$BREW_BIN" --prefix 2>/dev/null || true)/opt/node@22/bin/node"
    "$HOME/.nvm/versions/node/v${NODE_MAJOR}.*/bin/node"
  )
  local c
  for c in "${candidates[@]}"; do
    if [[ -x "$c" ]] && [[ "$("$c" --version 2>/dev/null)" =~ ^v${NODE_MAJOR}\. ]]; then
      echo "$c"; return 0
    fi
  done
  return 1
}

resolve_node_dir() { resolve_node | xargs dirname; }

# `pnpm` may be provided by corepack (preferred, matches the plan) or a global install.
# corepack shims are node scripts, so they only run when their node is on PATH.
resolve_pnpm() {
  if have pnpm && [[ "$(pnpm --version 2>/dev/null)" != "not-found" ]]; then
    command -v pnpm; return 0
  fi
  local nd; nd="$(resolve_node_dir 2>/dev/null || true)"
  if [[ -n "$nd" && -x "$nd/pnpm" ]]; then echo "$nd/pnpm"; return 0; fi
  return 1
}

# Print a pnpm version, always with its node resolvable.
pnpm_version() {
  local nd; nd="$(resolve_node_dir 2>/dev/null || true)"
  if [[ -n "$nd" ]]; then PATH="$nd:$PATH" "$1" --version 2>/dev/null
  else "$1" --version 2>/dev/null; fi
}

# Print a node-managed binary's version with its node resolvable.
node_version() {
  local nd; nd="$(resolve_node_dir 2>/dev/null || true)"
  if [[ -n "$nd" ]]; then PATH="$nd:$PATH" "$1" --version 2>/dev/null
  else "$1" --version 2>/dev/null; fi
}

# --- brew --------------------------------------------------------------------

need_brew() {
  have brew && return 0
  MISSING+=("brew (Homebrew, install from https://brew.sh)")
  return 1
}

brew_install_formula() {
  local formula="$1" kind="${2:-formula}"
  if need_brew; then
    info "installing ${kind} ${formula}"
    brew install "$formula"
  fi
}

# --- checks ------------------------------------------------------------------

check() {
  local name="$1"; shift
  if "$@" >/dev/null 2>&1; then ok "$name"; else fail "$name"; fi
}

probe() {
  local name="$1" detail="$2"
  if [[ -z "$detail" ]]; then fail "${name} (not found)"; MISSING+=("${name} - install: ${detail_hint:-$name}"); else ok "${name}"; fi
}

detail_hint=""

run_checks() {
  MISSING=()

  local uv_bin node_bin pnpm_bin
  uv_bin="$(resolve_uv || true)"
  node_bin="$(resolve_node || true)"
  pnpm_bin="$(resolve_pnpm || true)"

  if [[ -n "$uv_bin" ]]; then ok "uv ($("$uv_bin" --version 2>/dev/null | head -1))"
  else fail "uv"; MISSING+=("uv - install: brew install uv  (or: curl -LsSf https://astral.sh/uv/install.sh | sh)"); fi

  if [[ -n "$node_bin" ]]; then ok "node ($("$node_bin" --version))"
  else fail "node ${NODE_MAJOR}.x"; MISSING+=("node ${NODE_MAJOR}.x - install: brew install node@22"); fi

  if [[ -n "$pnpm_bin" ]]; then ok "pnpm ($(pnpm_version "$pnpm_bin"))"
  else fail "pnpm"; MISSING+=("pnpm - install: corepack enable pnpm  (run with node $NODE_MAJOR on PATH)"); fi

  if have git; then ok "git ($(git --version | awk '{print $3}'))"; else fail "git"; MISSING+=("git"); fi

  if [[ -x "$VENV/bin/python" ]]; then
    local v; v="$("$VENV/bin/python" --version 2>&1 | awk '{print $2}')"
    if [[ "$v" == "$PYTHON_VERSION".* ]]; then ok "python ${v} (venv)"
    else fail "python ${v} (venv) - need ${PYTHON_VERSION}.x"; MISSING+=("python ${PYTHON_VERSION} in backend/.venv - run: bash scripts/bootstrap.sh"); fi
  else
    fail "backend/.venv"; MISSING+=("backend/.venv - run: bash scripts/bootstrap.sh")
  fi

  if have docker; then
    if docker compose version >/dev/null 2>&1; then
      ok "docker compose ($(docker compose version --short 2>/dev/null))"
      # A stopped Desktop means migrations and integration tests cannot run.
      if docker info >/dev/null 2>&1; then
        ok "docker daemon running"
      else
        warn "docker daemon not running - start Docker Desktop"
      fi
    else fail "docker compose plugin"; MISSING+=("docker compose plugin - reinstall Docker Desktop"); fi
  else
    fail "docker"; MISSING+=("docker - install Docker Desktop from https://docs.docker.com/desktop/install/mac-install/")
  fi

  if [[ -d "$FRONTEND/node_modules" ]]; then ok "frontend/node_modules"
  else fail "frontend/node_modules"; MISSING+=("frontend/node_modules - run: bash scripts/bootstrap.sh"); fi

  if [[ -x "$VENV/bin/pre-commit" ]]; then ok "pre-commit ($("$VENV/bin/pre-commit" --version 2>/dev/null))"
  else fail "pre-commit"; MISSING+=("pre-commit - run: bash scripts/bootstrap.sh"); fi
}

report() {
  if [[ ${#MISSING[@]} -eq 0 ]]; then
    printf '\n%stoolchain OK%s\n' "$GREEN" "$OFF"
    return 0
  fi
  printf '\n%smissing or broken (%d):%s\n' "$RED" "${#MISSING[@]}" "$OFF" >&2
  local m
  for m in "${MISSING[@]}"; do printf '  - %s\n' "$m" >&2; done
  printf '\nfix the items above, then re-run: bash scripts/bootstrap.sh\n' >&2
  return 1
}

if [[ $CHECK_ONLY -eq 1 ]]; then
  run_checks
  report
  exit $?
fi

# --- install -----------------------------------------------------------------

info "repository: $REPO_ROOT"

# 1. uv
if ! resolve_uv >/dev/null; then
  if need_brew; then
    info "installing uv via Homebrew"
    brew install uv
  else
    info "installing uv via standalone installer"
    curl -LsSf https://astral.sh/uv/install.sh | sh
  fi
fi
UV_BIN="$(resolve_uv)" || die "uv still not available after install"
ok "uv $("$UV_BIN" --version | head -1)"

# 2. Node 22 + pnpm
if ! resolve_node >/dev/null; then
  need_brew || die "node ${NODE_MAJOR} is required and Homebrew is unavailable"
  info "installing node@${NODE_MAJOR} via Homebrew (keg-only; not added to your PATH)"
  brew install "node@${NODE_MAJOR}"
fi
NODE_DIR="$(resolve_node_dir)" || die "node ${NODE_MAJOR} not resolvable after install"
NODE_BIN="$NODE_DIR/node"
ok "node $("$NODE_BIN" --version) ($NODE_BIN)"

if ! resolve_pnpm >/dev/null; then
  if [[ -x "$NODE_DIR/corepack" ]]; then
    info "enabling pnpm through corepack"
    "$NODE_DIR/corepack" enable pnpm --install-directory "$NODE_DIR" || \
      COREPACK_HOME="$NODE_DIR" "$NODE_DIR/corepack" pnpm --version || warn "corepack enable failed"
  fi
  if [[ -x "$NODE_DIR/pnpm" ]] || resolve_pnpm >/dev/null; then
    ok "pnpm $(pnpm_version "$(resolve_pnpm)")"
  else
    warn "pnpm not available; install it with: npm install -g pnpm   (or brew install pnpm)"
  fi
fi

# 3. Docker Desktop: promptable on macOS, so never install silently.
if ! have docker; then
  warn "Docker is not installed."
  warn "Install Docker Desktop: https://docs.docker.com/desktop/install/mac-install/"
  warn "It provides the PostgreSQL 16 + pgvector and Redis services this app needs."
  if [[ -t 0 ]] && [[ "${SKIP_DOCKER_PROMPT:-0}" != "1" ]]; then
    read -r -p "Open the Docker Desktop download page now? [y/N] " reply || reply="n"
    if [[ "$reply" =~ ^[Yy]$ ]]; then open "https://docs.docker.com/desktop/install/mac-install/" || true; fi
  fi
fi

# 4. Python env
if [[ ! -x "$VENV/bin/python" ]] || ! "$VENV/bin/python" --version 2>&1 | grep -q "$PYTHON_VERSION"; then
  info "creating backend/.venv on Python ${PYTHON_VERSION}"
  (cd "$BACKEND" && "$UV_BIN" venv --python "$PYTHON_VERSION")
fi
PY="$VENV/bin/python"
ok "python $("$PY" --version 2>&1 | awk '{print $2}')"

info "syncing backend dependencies"
(cd "$BACKEND" && "$UV_BIN" sync --all-groups)
ok "backend dependencies installed"

# 5. Playwright chromium
if [[ ! -d "$HOME/Library/Caches/ms-playwright" ]]; then
  info "installing Playwright chromium"
  (cd "$BACKEND" && "$VENV/bin/python" -m playwright install chromium) || warn "playwright install failed; re-run later"
else
  ok "playwright chromium present"
fi

# 6. Frontend deps
if [[ -f "$FRONTEND/package.json" ]]; then
  if resolve_pnpm >/dev/null; then
    info "installing frontend dependencies"
    (cd "$FRONTEND" && PATH="$NODE_DIR:$PATH" "$(resolve_pnpm)" install)
    ok "frontend dependencies installed"
  else
    warn "pnpm unavailable; skipping frontend install (see warning above)"
  fi
else
  warn "frontend/package.json not present yet; skipping"
fi

# 7. Pre-commit: install the git hook and build its hook environments once, so
#    the first commit does not pay for it.
if [[ -x "$VENV/bin/pre-commit" ]]; then
  info "installing the pre-commit hook"
  (cd "$REPO_ROOT" && "$VENV/bin/pre-commit" install --install-hooks) || \
    warn "pre-commit hook install failed - run: backend/.venv/bin/pre-commit install"
else
  warn "pre-commit not installed; skipping hook install"
fi

# 8. Local env file
if [[ ! -f "$REPO_ROOT/.env" ]]; then
  cp "$REPO_ROOT/.env.example" "$REPO_ROOT/.env"
  info "created .env from .env.example - review it and fill in your keys"
else
  ok ".env present"
fi

printf '\n'
run_checks
report
