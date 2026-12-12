SHELL := /usr/bin/env bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

BACKEND := backend
FRONTEND := frontend
VENV := $(abspath $(BACKEND))/.venv
UV ?= $(shell command -v uv 2>/dev/null || echo /opt/homebrew/bin/uv)
COMPOSE := docker compose
PNPM ?= $(abspath scripts/pnpm.sh)

# Everything the backend runs comes from the pinned venv, never the system Python.
BIN := $(VENV)/bin
PYTEST := $(BIN)/pytest
RUFF := $(BIN)/ruff
MYPY := $(BIN)/mypy
ALEMBIC := $(BIN)/alembic

# `llm` and `eval` are nightly-only: they hit a real provider and are slow.
TEST_ARGS ?= -m "not llm and not eval"
E2E_ARGS ?=

.PHONY: help
help: ## Show this help
	@grep -hE '^[a-zA-Z0-9_.-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# --- Phase 0: toolchain ------------------------------------------------------

.PHONY: bootstrap
bootstrap: ## Install toolchain + deps (idempotent)
	@bash scripts/bootstrap.sh

.PHONY: check-toolchain
check-toolchain: ## Verify toolchain only (CI uses this)
	@bash scripts/bootstrap.sh --check

# --- Services ----------------------------------------------------------------

.PHONY: up
up: ## Start Postgres + Redis
	@$(COMPOSE) up -d
	@$(COMPOSE) ps

.PHONY: up-browser
up-browser: ## Start stack with Playwright Chromium (autofill/submission)
	@BACKEND_BUILD_TARGET=browser $(COMPOSE) up -d --build
	@$(COMPOSE) ps

.PHONY: down
down: ## Stop services (keeps volumes)
	@$(COMPOSE) down

.PHONY: destroy
destroy: ## Stop services and DELETE all local data
	@read -p "This deletes Postgres and Redis volumes. Continue? [y/N] " a; [ "$$a" = y ] || exit 1; $(COMPOSE) down -v

# --- Database ----------------------------------------------------------------

.PHONY: migrate
migrate: ## Apply migrations
	@cd $(BACKEND) && $(ALEMBIC) upgrade head

.PHONY: migrate-down
migrate-down: ## Roll back one migration
	@cd $(BACKEND) && $(ALEMBIC) downgrade -1

.PHONY: revision
revision: ## Autogenerate a migration: make revision M="add x"
	@cd $(BACKEND) && $(ALEMBIC) revision --autogenerate -m "$(M)"

.PHONY: seed
seed: ## Load development seed data
	@cd $(BACKEND) && $(BIN)/python -m app.infrastructure.db.seed

# --- Quality -----------------------------------------------------------------

.PHONY: lint
lint: ## ruff check + format check, frontend eslint/prettier
	@cd $(BACKEND) && $(RUFF) check --config pyproject.toml ../backend ../tests
	@cd $(BACKEND) && $(RUFF) format --check --config pyproject.toml ../backend ../tests
	@cd $(FRONTEND) && $(PNPM) lint

.PHONY: format
format: ## Apply formatters
	@cd $(BACKEND) && $(RUFF) check --fix --config pyproject.toml ../backend ../tests
	@cd $(BACKEND) && $(RUFF) format --config pyproject.toml ../backend ../tests
	@cd $(FRONTEND) && $(PNPM) format

.PHONY: precommit
precommit: ## Run the pre-commit gate over every file
	@$(BIN)/pre-commit run --all-files

.PHONY: precommit-install
precommit-install: ## Install the git hook (run once after cloning)
	@$(BIN)/pre-commit install --install-hooks

# Fixtures that must hold a *real-shaped* credential: the redactor's tests
# only mean something if the key looks like a key. These two files are the
# allow-list, by path, so nothing else is exempt from the scan below.
SECRET_FIXTURES := \
  --exclude=tests/unit/infrastructure/test_logging_redaction.py \
  --exclude=tests/integration/test_observability.py

.PHONY: secrets
secrets: ## Fail if anything secret-looking is tracked
	@! git ls-files -z | xargs -0 grep -lEI \
	  '(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|xox[baprs]-[A-Za-z0-9-]{10,})' \
	  --exclude-dir=node_modules --exclude-dir=.venv $(SECRET_FIXTURES) || \
	  (echo "possible secret in a tracked file (see above); rotate it and gitignore the source" && false)
	@echo "no secrets in tracked files"

.PHONY: typecheck
typecheck: ## mypy --strict, tsc --noEmit
	@cd $(BACKEND) && $(MYPY)
	@cd $(FRONTEND) && $(PNPM) typecheck

.PHONY: test-mcp
test-mcp: ## Offline MCP contracts, OIDC verification and real stdio SDK clients; no DB
	@cd $(BACKEND) && $(PYTEST) -c pyproject.toml -m "" ../tests/unit/application/test_external_capabilities.py ../tests/unit/application/test_operations.py ../tests/integration/test_mcp_stdio.py ../tests/unit/infrastructure/test_mcp_oidc.py ../tests/unit/application/test_mcp_backend_boundary.py ../tests/unit/interfaces/test_mcp_hosted_startup.py

.PHONY: contracts
contracts: ## Architecture import contracts (domain must stay framework-free)
	@cd $(BACKEND) && $(BIN)/lint-imports

# --- Tests -------------------------------------------------------------------

.PHONY: test
test: ## Unit + integration tests (skips llm/eval)
	@cd $(BACKEND) && $(PYTEST) -c pyproject.toml $(TEST_ARGS) $(TEST_ARGS_EXTRA)

.PHONY: test-unit
test-unit: ## Unit tests only
	@cd $(BACKEND) && $(PYTEST) -c pyproject.toml -m unit $(TEST_ARGS_EXTRA)

.PHONY: test-integration
test-integration: ## Integration tests (starts testcontainers)
	@cd $(BACKEND) && $(PYTEST) -c pyproject.toml -m integration $(TEST_ARGS_EXTRA)

.PHONY: test-all
test-all: ## Everything including llm/eval (needs real provider keys)
	@cd $(BACKEND) && $(PYTEST) -c pyproject.toml -m "" $(TEST_ARGS_EXTRA)

.PHONY: coverage
coverage: ## Tests with coverage report
	@cd $(BACKEND) && $(PYTEST) -c pyproject.toml $(TEST_ARGS) --cov --cov-report=term-missing --cov-report=html $(TEST_ARGS_EXTRA)

.PHONY: e2e
e2e: ## Browser end-to-end tests (starts the API, the UI and the fake ATS)
	@cd $(FRONTEND) && $(PNPM) test:e2e $(E2E_ARGS)

.PHONY: test-browser
test-browser: ## Playwright-driven backend browser tests
	@cd $(BACKEND) && $(PYTEST) -c pyproject.toml ../tests/browser -m ""

.PHONY: evals
evals: ## Scoring eval suites
	@cd $(BACKEND) && $(PYTEST) -c pyproject.toml -m "llm or eval" -v

# --- Tests in Docker --------------------------------------------------------
# The suite image (Dockerfile.test) runs the same gates as the host targets
# above, with no host Python and no host venv. The image is built once and then
# reused: `docker run --rm job-agent-test <args>` overrides CMD to run any
# subset, e.g. `docker run --rm job-agent-test pytest -c pyproject.toml
# ../tests/evals -m eval`.

.PHONY: docker-test
docker-test: ## Offline gate in Docker: ruff, mypy, contracts, unit+contract tests
	@docker build -f Dockerfile.test --target runtime -t job-agent-test .
	@docker run --rm job-agent-test

.PHONY: docker-test-browser
docker-test-browser: ## Browser gate in Docker (builds the Chromium stage)
	@docker build -f Dockerfile.test --target browser -t job-agent-test-browser .
	@docker run --rm job-agent-test-browser

.PHONY: docker-test-llm
docker-test-llm: ## Real-provider evals in Docker (export APP_LLM__API_KEY first)
	@docker build -f Dockerfile.test --target runtime -t job-agent-test .
	@docker run --rm -e APP_LLM__API_KEY="$${APP_LLM__API_KEY:-}" job-agent-test \
		pytest -c pyproject.toml ../tests/evals/test_real_provider.py -m llm -v

.PHONY: docker-test-shell
docker-test-shell: ## A shell inside the suite image, for debugging a gate
	@docker build -f Dockerfile.test --target runtime -t job-agent-test .
	@docker run --rm -it job-agent-test bash

# --- Dev servers -------------------------------------------------------------

.PHONY: dev
dev: ## Run API, worker, scheduled discovery and frontend together
	@bash scripts/dev.sh

.PHONY: dev-api
dev-api: ## Run the API only
	@cd $(BACKEND) && $(BIN)/uvicorn app.interfaces.api.app:create_app --factory --reload --host 127.0.0.1 --port 8000

.PHONY: dev-worker
dev-worker: ## Run the Celery worker
	@cd $(BACKEND) && $(BIN)/celery -A app.infrastructure.queue.celery_app:celery_app worker --loglevel=info

.PHONY: dev-beat
dev-beat: ## Run Celery beat (scheduled discovery)
	@cd $(BACKEND) && $(BIN)/celery -A app.infrastructure.queue.celery_app:celery_app beat --loglevel=info

.PHONY: dev-frontend
dev-frontend: ## Run Vite dev server
	@cd $(FRONTEND) && $(PNPM) dev

.PHONY: fake-ats
fake-ats: ## Run the local fake ATS server (e2e target)
	@cd $(BACKEND) && $(BIN)/python -m tests.fake_ats.server

.PHONY: clean
clean: ## Remove build/test artifacts
	@rm -rf $(BACKEND)/.pytest_cache $(BACKEND)/.mypy_cache $(BACKEND)/.ruff_cache $(BACKEND)/htmlcov
	@rm -rf $(FRONTEND)/node_modules/.vite $(FRONTEND)/playwright-report $(FRONTEND)/test-results

.PHONY: test-mcp-integration
test-mcp-integration: ## MCP SQL/SDK/OAuth/review workflows; needs migrated test DB and Chromium
	@cd $(BACKEND) && $(PYTEST) -c pyproject.toml -m "" ../tests/integration/test_mcp_*.py ../tests/integration/test_capability_operations_sql.py

.PHONY: reliability-benchmark reliability-benchmark-full
reliability-benchmark: ## Offline reliability and context-size benchmark
	@$(BIN)/python scripts/benchmark_reliability.py --output var/reliability-benchmark.json

reliability-benchmark-full: ## Real SQL/browser acceptance journeys on disposable infrastructure
	@$(BIN)/python scripts/benchmark_reliability.py --full --output var/reliability-benchmark.json
