# AI Job Search & Application Agent

Local-first, single-candidate job search and application agent. Finds roles,
scores fit, prepares applications, and stops for your review before anything is
submitted.

Two properties shape every design decision:

- **Nothing is submitted without you.** The default mode is `PREPARE_ONLY`. The
  pipeline prepares an application to `READY_FOR_REVIEW`; a human clicks
  Submit. There is no autonomous-submission code path.
- **Nothing is invented about you.** Every claim in an application is verified
  against your own CV text by a deterministic check before it can be used. An
  unverified claim blocks the field rather than reaching an employer.

## Requirements

| Tool | Version | Notes |
| --- | --- | --- |
| Python | 3.12 | managed by `uv`; do not use the system Python |
| Node | 22 LTS | for `frontend/` |
| pnpm | 9+ | via `corepack` |
| Docker Desktop | any recent | provides PostgreSQL 16 + pgvector and Redis |

## Quick start

```bash
git clone <this repo> && cd job_hunting_assitant
bash scripts/bootstrap.sh      # installs the toolchain and dependencies
make up                        # start PostgreSQL and Redis
cp .env.example .env           # then edit: add your LLM key and master key
make migrate                   # apply the schema
make dev                       # API on :8000, UI on :5173
```

Verify the toolchain at any time:

```bash
bash scripts/bootstrap.sh --check
```

If a native Postgres or another project already holds port 5432, change
`POSTGRES_PORT` and `REDIS_PORT` in `.env` and update the matching
`APP_DATABASE__*` and `APP_REDIS__*` URLs.

## Commands

```
make bootstrap      install toolchain + dependencies (idempotent)
make up / down      start / stop PostgreSQL and Redis
make migrate        apply migrations
make test           unit + integration tests (skips llm and eval)
make lint           ruff + eslint
make typecheck      mypy --strict + tsc
make contracts      architecture import contracts (domain must stay framework-free)
make e2e            browser end-to-end tests
make dev            API, worker and UI together
```

## Layout

```
backend/app/
  domain/         entities, value objects, ports — no framework imports
  application/    use cases, DTOs, transaction boundaries
  infrastructure/ postgres, litellm, playwright, fx, celery, crypto
  interfaces/     FastAPI, CLI, SSE
  agents/         thin specialists: prompt + strict schema + gateway call
  prompts/        versioned prompt files
frontend/src/     React 19 + Vite + Tailwind v4 shell
tests/            unit, integration, browser, evals
docs/             architecture, api, security, ats-adapters, ai-evaluation
```

The dependency rule is `interfaces -> application -> domain <- infrastructure`,
and it is enforced by `make contracts`, not by review.

## Status

Phase 0 and Phase 1 are complete: toolchain, schema, API surface, observability
and the UI shell. Phases 2-10 (profile/CV, discovery, matching, the application
engine, review, submission, queue, analytics, hardening) start only once the
prior gate is green.

See [`docs/architecture.md`](docs/architecture.md) for the traceability table,
the pinned dependency set, and the hazards recorded while building this.

## Privacy

Local-first and loopback-bound by default. CVs, answers and cookies are
encrypted at rest; LLM egress is explicit and shown in the UI. The API refuses
to bind to a non-loopback address unless you set `ALLOW_REMOTE_BIND=true`
explicitly.

Compliance boundaries for job discovery are enforced in code: per-domain
`robots.txt` decisions surfaced in the UI, conservative rate limits, and no
login/session reuse, stealth plugins, proxy rotation, or CAPTCHA/MFA bypass.
An override is possible but writes an audit row attributing the ToS decision to
you.
