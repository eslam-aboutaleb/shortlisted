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

## Features

**Onboarding wizard.** A five-step guided flow — CV upload, target roles,
locations & remote type, salary expectations, and per-cycle application
caps. The draft is persisted to `sessionStorage` on every change and
restored on reload, so a refresh mid-wizard loses nothing. Each step
validates before you advance, with errors tied to their controls through
`aria-describedby`/`aria-invalid` and announced via `role="alert"`.

**CV intake.** Drag-and-drop or browse upload with real progress
(`XMLHttpRequest`, since `fetch` exposes no upload-progress event), then
server-side parsing with status polling. The extracted profile is shown
for review and is editable per section; edits update the draft immediately
and are pushed to the profile API.

**Salary intelligence.** Free-text salary parsing across currencies and
cadences: `$90k–$120k`, `£45,000 per annum`, `EGP 25,000 monthly`,
`₹12 LPA` (lakh/crore), European decimals (`60.500,00`), and more.
Figures are annualized and normalized to a monthly view using documented
working-time assumptions. Bonus and equity are recorded beside the base,
never inside it. The never-a-wrong-guess rule means ambiguous or
malformed input yields `None` plus an explanatory warning — never a
fabricated figure that would silently break the salary-floor filter.

**Deduplication.** The same job posted by three sources collapses to one
fingerprint: the company name is normalized (suffixes such as `Inc`/`Ltd`/
`GmbH` stripped, alias registry applied), the title is case-folded to
alphanumerics, and the URL is canonicalized (tracking parameters dropped,
query sorted, host/scheme lower-cased, fragment and trailing slashes
removed). A posted-at fallback buckets the day, so a repost hours later
still matches.

**Embeddings.** A LiteLLM-backed provider resolves the embedding model
from the `embeddings` settings role, embeds texts in one batched call, and
caches by sha256 content hash in a bounded LRU (so a rebuild re-embeds
nothing unchanged and a long-lived process cannot grow the cache without
limit). A deterministic fake provider backs the tests.

**Human-in-the-loop.** The default mode is `PREPARE_ONLY`: the pipeline
prepares an application to `READY_FOR_REVIEW` and stops. There is no
autonomous-submission code path. Per-cycle caps (discover/shortlist/
prepare/submit) bound what one discovery cycle may do.

**Privacy & security.** Local-first and loopback-bound by default. CVs,
answers and cookies are encrypted at rest (master key from the OS keychain
or `APP_SECURITY__MASTER_KEY`); LLM egress is explicit and shown in the
UI. The API is token-authenticated when a token is configured, and every
failure is an RFC 7807 problem detail with a stable `code`.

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
and the UI shell. The onboarding wizard (spec §89), the salary domain
(§8, §3.5.3), job deduplication fingerprints (§3.4) and the embedding
providers (sub-plan 2.3.3) are landed and unit-tested. Phases 2-10
(profile/CV, discovery, matching, the application engine, review,
submission, queue, analytics, hardening) start only once the prior gate
is green.

Test coverage of the changed modules is 97% (salary value objects 100%,
salary parser 99%, embeddings 92-100%). The full backend suite is 803
unit tests; the integration suite additionally requires the Docker
containers (`make up`) and is exercised by `make test`.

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
