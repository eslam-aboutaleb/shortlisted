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
  unverified claim blocks the field rather than reaching an employer. The check
  is not optional either: a planner built without it refuses to run, so the
  property cannot depend on every call site remembering it.

## Features

**Onboarding wizard.** An eight-step guided flow — CV upload, target roles,
locations & remote type, salary expectations, per-cycle application caps,
excluded companies, advanced filters, and a review screen that shows the
whole draft before anything runs. Step state lives in the URL, so a
reload mid-wizard restores the step you were on, and the draft itself is
persisted to `sessionStorage` on every change. Each step validates before
you advance, with errors tied to their controls through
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
A cross-currency floor is compared through an injected rate provider that
records its own source and timestamp; a pair nothing can quote stays
`SALARY_UNKNOWN` rather than being converted at a rate this repository
made up.

**Deduplication.** The same job posted by three sources collapses to one
fingerprint: the company name is normalized (suffixes such as `Inc`/`Ltd`/
`GmbH` stripped, alias registry applied), the title is case-folded to
alphanumerics, and the URL is canonicalized (tracking parameters dropped,
query sorted, host/scheme lower-cased, fragment and trailing slashes
removed). A posted-at fallback buckets the day, so a repost hours later
still matches.

**Monitored discovery.** Start a one-off search from the dashboard, or leave
the worker and Celery Beat running for recurring searches. The default cadence
is every 30 minutes and can be changed with `APP_QUEUE__DISCOVERY_CRON`. Job
search is opt-in: set `APP_DISCOVERY__WEB_SEARCH_ENABLED=true` and provide a
SerpAPI key in `APP_DISCOVERY__SERPAPI_API_KEY`. The key travels in a header,
never in a URL; one query pulls at most `APP_DISCOVERY__SERPAPI_MAX_PAGES`
pages (5 by default, because each page is a billed request), a 429 is
retried as a transient throttle, and no link a provider hands back is ever
fetched. A source that fails transiently is retried within a bounded budget
and then skipped and recorded: one unavailable source never fails the cycle.
The API and worker build the same configured source, and the readiness probe
reports which capabilities — sources, fit scoring, exchange rates — are not
configured rather than claiming coverage it cannot provide.

Run one Celery Beat scheduler per deployment; multiple schedulers can enqueue
the same scheduled tick.

**Embeddings.** A LiteLLM-backed provider resolves the embedding model
from the `embeddings` settings role, embeds texts in one batched call, and
caches by sha256 content hash in a bounded LRU (so a rebuild re-embeds
nothing unchanged and a long-lived process cannot grow the cache without
limit). A deterministic fake provider backs the tests.

**Human-in-the-loop.** The default mode is `PREPARE_ONLY`: the pipeline
prepares an application to `READY_FOR_REVIEW` and stops. There is no
autonomous-submission code path. Per-cycle caps (discover/shortlist/
prepare/submit) bound what one discovery cycle may do.

For a specific job, **Auto-fill to review** opens the application form, fills
grounded answers where possible, and stops at the review step. You inspect the
answers and explicitly approve each submission. The automatic assistance does
not send applications on its own.

When the browser cannot verify a vendor's confirmation, the application is
left `SUBMISSION_UNCERTAIN` rather than called either way. Two edges lead out
of it and neither is taken on the system's own initiative: `confirm-submission`
records that it went out on your own word (with the artefact the confirmation
showed you), and `retry` returns the application to a fresh review cycle.
A retry never goes straight back to submitting, preserves the attempt count
and every answer already typed, and never closes a browser that is still
running.

A submission is identified by the `Idempotency-Key` header it carries: the
commit decides before the browser is released, a replayed key answers the
recorded result instead of clicking a second form, and a second submit that
arrives while the first is still clicking is refused. Without the header a
submission is refused outright, because nothing could then answer a replay
of it.

**Privacy & security.** Local-first and loopback-bound by default. CVs,
answers and cookies are encrypted at rest (AES-256-GCM, master key from the OS
keychain or `APP_SECURITY__MASTER_KEY`); rotating the master key does not
orphan what is already stored, because a ciphertext names the key generation
it was sealed under. LLM egress is explicit and shown in the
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
make dev                       # API, scheduled discovery, worker and UI
```

For job fetching, also set `APP_DISCOVERY__WEB_SEARCH_ENABLED=true` and
`APP_DISCOVERY__SERPAPI_API_KEY` in `.env`. `make dev` starts Celery Beat as
well as the API and worker, so configured searches recur at
`APP_QUEUE__DISCOVERY_CRON` (30 minutes by default).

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
make test-unit      the unit gate only — no Docker, no network
make lint           ruff + eslint
make typecheck      mypy --strict + tsc
make contracts      architecture import contracts (domain must stay framework-free)
make e2e            browser end-to-end tests (starts the fake ATS)
make evals          the offline scoring/answer evaluation suite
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
docs/             architecture, api, ats-adapters, ai-evaluation
```

The dependency rule is `interfaces -> application -> domain <- infrastructure`,
and it is enforced by `make contracts`, not by review.

## Status

Every part of the system described in this file is implemented and landed:
schema, domain, discovery, sources, ranking, the application engine, the
human review gate, submission with its safety and idempotency guards, the
queue and workers, analytics, observability, testing and the AI evaluation
suite.

The gates in use:

| Gate | Command | State |
| --- | --- | --- |
| Unit | `make test-unit` | 2276 passed, 8 xfailed |
| Evals | `make evals` | 158 passed (offline, scripted provider) |
| Lint/format | `make lint` | ruff + eslint clean |
| Types | `make typecheck` | mypy strict + tsc clean |
| Architecture | `make contracts` | import-linter clean |

The integration suite additionally requires the Docker containers (`make up`)
and is exercised by `make test`; the browser suite drives real Chromium
against the fake ATS in `tests/fake_ats/`, so no vendor sandbox or internet
access is needed.

See [`docs/architecture.md`](docs/architecture.md) for the traceability table,
the pinned dependency set, and the hazards recorded while building this.

## Privacy

Local-first and loopback-bound by default. CVs, answers and cookies are
encrypted at rest; LLM egress is explicit and shown in the UI. The API refuses
to bind to a non-loopback address unless you set
`APP_SERVER__ALLOW_REMOTE_BIND=true` explicitly.

Compliance boundaries for job discovery are enforced in code: per-domain
`robots.txt` decisions surfaced in the UI, conservative rate limits, and no
login/session reuse, stealth plugins, proxy rotation, or CAPTCHA/MFA bypass.
An override is possible but writes an audit row attributing the ToS decision to
you.

Prometheus carries that decision as a *bounded* label: the two compliance
counters (`jobagent_compliance_decisions_total`,
`jobagent_compliance_overrides_total`) are labelled with the registrable
`domain`, not the raw host, so the series count cannot grow with the web. A
dashboard that grouped either of them by `host` must be rewritten to `domain` —
a query selecting the old label returns nothing rather than erroring. The full
host stays in the log line and the span.
