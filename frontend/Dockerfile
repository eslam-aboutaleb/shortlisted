# syntax=docker/dockerfile:1
# ---------------------------------------------------------------------------
# Frontend image, three stages:
#
#   deps    - install the exact dependency tree from pnpm-lock.yaml. Only the
#             manifests are copied first, so this layer is cached until they
#             change, and the pnpm store sits on a BuildKit cache mount so an
#             unrelated rebuild skips the downloads entirely.
#   build   - `pnpm build`: tsc -b (typecheck) + vite build + the bundle-budget
#             gate - the same command CI runs. Only dist/ reaches runtime.
#   runtime - nginx serving dist/ as an SPA and proxying /api to the backend,
#             so the browser keeps calling same-origin /api/... - the contract
#             the Vite dev proxy provides in development (vite.config.ts).
#
# pnpm is installed at the version pinned by package.json "packageManager";
# the committed lockfile can only be read by that version (see .npmrc).
# ---------------------------------------------------------------------------
FROM node:22-alpine AS deps

WORKDIR /app

# Manifests only: this layer invalidates when the lockfile changes, not on
# every source edit. pnpm-workspace.yaml carries the allowBuilds approvals
# that pnpm 12 requires or the install fails with ERR_PNPM_IGNORED_BUILDS.
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml .npmrc ./

RUN npm install --global --silent \
    "pnpm@$(node -p 'require("./package.json").packageManager.split("@")[1]')"

RUN --mount=type=cache,id=pnpm-store,target=/pnpm/store \
    pnpm install --frozen-lockfile --store-dir /pnpm/store

# --- build ------------------------------------------------------------------
FROM node:22-alpine AS build

WORKDIR /app

COPY package.json pnpm-lock.yaml pnpm-workspace.yaml .npmrc ./
RUN npm install --global --silent \
    "pnpm@$(node -p 'require("./package.json").packageManager.split("@")[1]')"

COPY --from=deps /app/node_modules ./node_modules
# .dockerignore keeps node_modules, dist and test artefacts out of the context,
# so this cannot clobber the tree installed above.
COPY . .

# tsc -b, vite build, scripts/check-bundle-budget.mjs - identical to CI.
RUN pnpm build

# --- runtime ----------------------------------------------------------------
FROM nginx:1.27-alpine AS runtime

# Where /api is forwarded. docker-compose overrides this to point at the
# host-gateway uvicorn; the default keeps a bare `docker run` working.
ENV API_UPSTREAM=http://host.docker.internal:8000

COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80
