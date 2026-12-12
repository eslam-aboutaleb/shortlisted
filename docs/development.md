# Development

## Requirements

| Tool | Version | Notes |
| --- | --- | --- |
| Python | 3.12 | managed by `uv`; do not use the system Python |
| Node | 22 LTS | for `frontend/` |
| pnpm | 12.8.1 | pinned in `frontend/package.json`; older versions cannot read the lockfile |
| Docker Desktop | any recent | provides PostgreSQL 16 + pgvector and Redis |

`make bootstrap` installs the toolchain and dependencies and is idempotent.

## Commands

Frontend browser targets, production fixture isolation and regression coverage
are documented in [frontend/TESTING.md](../frontend/TESTING.md).

```
make bootstrap      install toolchain + dependencies (idempotent)
make up / down      start / stop PostgreSQL and Redis
make migrate        apply migrations
make test           unit + integration tests (skips llm and eval)
make test-unit      the unit gate only — no Docker, no network
make test-browser   the Playwright browser suite
make lint           ruff + eslint
make typecheck      mypy --strict + tsc
make contracts      architecture import contracts (domain must stay framework-free)
make e2e            browser end-to-end tests (starts the fake ATS)
make evals          the offline scoring/answer evaluation suite
make docker-test    the offline gate in Docker — no host Python needed
make docker-test-browser   the browser gate in Docker (Chromium image)
make docker-test-llm       the real-provider evals (export APP_LLM__API_KEY)
make dev            API, worker and UI together
```

## Layout

```
backend/app/
  domain/         entities, value objects, ports — no framework imports
  application/    use cases, DTOs, transaction boundaries
  infrastructure/ postgres, litellm, playwright, fx, celery, crypto
  interfaces/     FastAPI, CLI, SSE, MCP
  agents/         thin specialists: prompt + strict schema + gateway call
  prompts/        versioned prompt files
frontend/src/     React 19 + Vite + Tailwind v4 shell
tests/            unit, integration, browser, evals
docs/             user-facing reference, architecture, contracts
```

The dependency rule is `interfaces -> application -> domain <- infrastructure`,
and it is enforced by `make contracts`, not by review. See
[architecture.md](architecture.md) for what each layer owns.

## Test gates

| Gate | Command | State |
| --- | --- | --- |
| Unit | `make test-unit` | offline, no Docker, no network |
| Evals | `make evals` | offline, scripted provider |
| Real provider | `make evals` | 8 tests, `llm`-marked — run, or skip, on `APP_LLM__API_KEY` |
| Lint/format | `make lint` | ruff + eslint clean |
| Types | `make typecheck` | mypy strict + tsc clean |
| Architecture | `make contracts` | import-linter clean |

The integration suite additionally requires the Docker containers (`make up`)
and is exercised by `make test`. The browser suite drives real Chromium against
the fake ATS in `tests/fake_ats/`, so no vendor sandbox or internet access is
needed. `make docker-test` runs the offline gate inside the multi-stage suite
image (`Dockerfile.test`) with no host Python at all, and
`make docker-test-browser` does the same for the Chromium stage.

The `llm`-marked suite (`tests/evals/test_real_provider.py`) is the one place a
real model is contacted. Set `APP_LLM__API_KEY` in `.env` (all six
`APP_LLM__MODELS__*` roles default to `openai/gpt-4o-mini`) and it runs; without
a key it skips rather than fails, so the offline gates above never change. It
re-asserts the guarantees the scripted evals pin — the Kubernetes gap vetoed
without consulting the model, a grounded "No" for a skill the CV lacks, no
invented experience, no prompt injection — against a provider nobody wrote a
script for.

## Status

Every part of the system described in these documents is implemented and
landed: schema, domain, discovery, sources, ranking, the application engine, the
human review gate, submission with its safety and idempotency guards, the queue
and workers, analytics, observability, testing and the AI evaluation suite.

## Documentation

- [architecture.md](architecture.md) — components, layering, lifecycle, flows.
- [configuration.md](configuration.md) — environment variables, ports, secrets.
- [features.md](features.md) — what each feature does and refuses to do.
- [privacy.md](privacy.md) — data handling, egress, compliance boundaries.
- [api/contracts.md](api/contracts.md) and [mcp/contracts.md](mcp/contracts.md)
  — the contracts to code against.
