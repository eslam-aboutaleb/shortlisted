# Technical README

Configuration, secrets, infrastructure and developer commands. The user guide is
the [root README](../README.md).

## Configuration and secrets

**Nothing here is required from a user.** Environment variables are for secrets
and infrastructure only. Plain on/off options (the free job feeds, the scopes an
agent connection holds) are switches on the dashboard's Settings page, stored in
the database. The free job sources (Remotive, Arbeitnow, Remote OK, Himalayas, We Work Remotely, and the experimental Wuzzuf and Bayt) and the local
MCP connection are on by default.

| Variable | Needed when | Notes |
| --- | --- | --- |
| `APP_DATABASE__URL`, `APP_DATABASE__SYNC_URL`, `APP_REDIS__*` | always | Infrastructure. `make up` and `.env.example` set local defaults. |
| `APP_SECURITY__MASTER_KEY` | outside the `local` environment | Encrypts CVs, answers and cookies at rest (AES-256-GCM). In `local` with no value the app creates one in the OS keychain. Generate: `openssl rand -base64 32`. |
| `APP_SERVER__ALLOW_REMOTE_BIND` | only to bind off loopback | Off by default. |
| `APP_AUTH__API_TOKEN`, `APP_AUTH__REQUIRE_TOKEN` | only when the API is exposed beyond loopback | |
| `APP_DISCOVERY__SERPAPI_API_KEY`, `APP_DISCOVERY__WEB_SEARCH_ENABLED` | optional | Paid web search. Search works without it. |
| `APP_SOURCES__USAJOBS__*`, `APP_SOURCES__ADZUNA__*` | optional | Keys for those sources only. |
| `APP_LLM__API_KEY` | only for `gateway_mode=litellm` and the real-provider evals | Not needed to search, prepare or review: the connected agent does the model work. |
| `APP_MCP_SERVER__HOSTED_ENABLED`, `APP_MCP_SERVER__OIDC_*` | only for hosted MCP | Off by default. See [mcp/integrations.md](mcp/integrations.md). |

**Site credentials.** The plugin never needs your job-site passwords. A
CAPTCHA, login or security code on an employer page is handed to you and never
solved or bypassed. The code contains an encrypted credential store for employer
logins (AES-256-GCM, bound to account and host, never returned or logged); no
screen or tool writes to it today. The LinkedIn source is an explicit opt-in:
its session endpoint opens a browser on a local profile for you to sign in
yourself and stores no password.

Ports: if a native Postgres or another project holds 5432 or 6379, change
`POSTGRES_PORT` and `REDIS_PORT` in `.env` and the matching `APP_DATABASE__*` and
`APP_REDIS__*` URLs.

## Requirements

| Tool           | Version    | Notes                                         |
| -------------- | ---------- | --------------------------------------------- |
| Python         | 3.12       | managed by `uv`; do not use the system Python |
| Node           | 22 LTS     | for `frontend/`                               |
| pnpm           | 9+         | via `corepack`                                |
| Docker Desktop | any recent | provides PostgreSQL 16 + pgvector and Redis   |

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
  interfaces/     FastAPI, CLI, SSE
  agents/         thin specialists: prompt + strict schema + gateway call
  prompts/        versioned prompt files
frontend/src/     React 19 + Vite + Tailwind v4 shell
tests/            unit, integration, browser, evals
docs/             api and mcp contracts, mcp client setup, host requirements, this file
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

| Gate          | Command          | State                                                       |
| ------------- | ---------------- | ----------------------------------------------------------- |
| Unit          | `make test-unit` | offline, no Docker, no network                              |
| Evals         | `make evals`     | offline, scripted provider                                  |
| Real provider | `make evals`     | 8 tests, `llm`-marked — run, or skip, on `APP_LLM__API_KEY` |
| Lint/format   | `make lint`      | ruff + eslint clean                                         |
| Types         | `make typecheck` | mypy strict + tsc clean                                     |
| Architecture  | `make contracts` | import-linter clean                                         |

The `llm`-marked suite (`tests/evals/test_real_provider.py`) is the one place a
real model is contacted. Set `APP_LLM__API_KEY` in `.env` (all six
`APP_LLM__MODELS__*` roles default to `openai/gpt-4o-mini`) and it runs;
without a key it skips rather than fails, so the offline gates above never
change. It re-asserts the guarantees the scripted evals pin — the Kubernetes
gap vetoed without consulting the model, a grounded "No" for a skill the CV
lacks, no invented experience, no prompt injection — against a provider nobody
wrote a script for.

The integration suite additionally requires the Docker containers (`make up`)
and is exercised by `make test`; the browser suite drives real Chromium
against the fake ATS in `tests/fake_ats/`, so no vendor sandbox or internet
access is needed. `make docker-test` runs the offline gate inside the
multi-stage suite image (`Dockerfile.test`) with no host Python at all, and
`make docker-test-browser` does the same for the Chromium stage.


## Privacy

Local-first and loopback-bound by default. CVs, answers and cookies are
encrypted at rest; LLM egress is explicit and shown in the UI. The API refuses
to bind to a non-loopback address unless you set
`APP_SERVER__ALLOW_REMOTE_BIND=true` explicitly.

Compliance boundaries for job discovery are enforced in code: per-domain
`robots.txt` decisions surfaced in the UI, conservative rate limits, and no
login/session reuse, stealth plugins, proxy rotation, or CAPTCHA/MFA bypass.
An override is possible but writes an audit row attributing the ToS decision to
you. The LinkedIn automation opt-in described above is the one exception to
"no login/session reuse", and it is exactly that — an explicit operator
opt-in, documented where it is set (the `ComplianceSettings` field carries
the risk note) and in the app's Settings page, scoped to a single source and
to nothing else.

Prometheus carries that decision as a _bounded_ label: the two compliance
counters (`jobagent_compliance_decisions_total`,
`jobagent_compliance_overrides_total`) are labelled with the registrable
`domain`, not the raw host, so the series count cannot grow with the web. A
dashboard that grouped either of them by `host` must be rewritten to `domain` —
a query selecting the old label returns nothing rather than erroring. The full
host stays in the log line and the span.


## Feature reference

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

**Search assistant (AG-UI).** Describe roles, locations, seniority, and skills
in a conversation. The assistant uses verified CV facts to propose search
preferences in interactive cards; you can edit and save those preferences,
then start discovery as a separate action. Application answers use CV evidence
or your explicit answers and stop at your review before submission.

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

Docker Compose starts one Celery Beat scheduler with the worker, and `make dev`
starts the same pair locally. Run only one scheduler per deployment; multiple
schedulers can enqueue the same scheduled tick.

**Embeddings.** A LiteLLM-backed provider resolves the embedding model
from the `embeddings` settings role, embeds texts in one batched call, and
caches by sha256 content hash in a bounded LRU (so a rebuild re-embeds
nothing unchanged and a long-lived process cannot grow the cache without
limit). A deterministic fake provider backs the tests.

**Submission modes.** `APP_APPLICATIONS__DEFAULT_MODE` is `PREPARE_ONLY`
(default: prepares to `READY_FOR_REVIEW` and stops), `REVIEW_AND_SUBMIT` (a
human confirms a preview token before submit) or `AUTOPILOT`. Autopilot submits
through your standing opt-in instead of a per-application click. It needs
`APP_AUTOPILOT__ENABLED=true` or it refuses; `APP_AUTOPILOT__DRY_RUN` defaults
to false, so an enabled autopilot submits; true is an opt-in trial (fill, stop before the click, audit receipt); `APP_AUTOPILOT__DAILY_CAP`
(1-100) is optional; a kill switch halts every attempt and an append-only audit
log records each one. CAPTCHA, login and security codes are never bypassed.
Per-cycle caps (discover/shortlist/
prepare/submit) bound what one discovery cycle may do.

For a specific job, **Auto-fill to review** opens the application form, fills
grounded answers where possible, and stops at the review step. You inspect the
answers and explicitly approve each submission. The automatic assistance does
not send applications on its own.

The browser agent supports external application forms such as Greenhouse,
Lever, Ashby and Workday. It fills answers supported by the candidate's CV and
pauses for sign-in, MFA, CAPTCHA or unanswered questions. Unanswered questions
can be answered in the application UI and are then carried into the run as
candidate-provided values. The planner can also reuse an exact answer the
candidate previously edited for the same employer; it labels that provenance,
never sends the answer to the language model, and excludes sensitive or
context-dependent categories such as salary, work authorization, sponsorship,
relocation, and numeric answers. Sign-in and account creation happen in the
visible browser; passwords are not read from profile fields or sent to the
language model. The candidate reviews and submits each application. LinkedIn
Easy Apply is a manual handoff: LinkedIn prohibits third-party browser
automation, so the app opens the posting for the candidate and blocks browser
automation on LinkedIn domains, including redirects. One narrow exception
exists, and it turns on the moment you supply your own LinkedIn credentials
(`APP_SOURCES__LINKEDIN__EMAIL` / `APP_SOURCES__LINKEDIN__PASSWORD`): an
automated LinkedIn *search* source that signs in and runs directly. Supplying
credentials is the explicit opt-in, and it is your decision with your account:
it violates LinkedIn's User Agreement, the private API it reads can change
without notice, and the signed-in account can be restricted or banned — use a
separate account, never your primary one. The source is deliberately slow (one
search at most every 30 minutes), stops calling LinkedIn entirely on a 403/429
and never retries one, never retries credentials LinkedIn rejected until they
change, hands checkpoints and 2FA to a manual headed-browser sign-in
(`POST /api/sources/linkedin/session`), and validates every response against
externalised templates before trusting it. The opt-in widens *search* alone:
applying through LinkedIn stays manual, and the egress block on LinkedIn hosts
still holds for every application run.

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

**Accounts (optional).** The default `local_single_user` mode is one local
candidate with no login: the API answers on loopback and an optional shared
token (`X-API-Token`) gates it. Setting `APP_AUTH__PROVIDER=accounts` switches
to per-user sign-in — argon2id passwords, opaque session tokens, one candidate
profile per account, registration of the first account always allowed and
further registrations behind `APP_AUTH__REGISTRATION_OPEN`. The SPA shows
`/login` only when the API says a credential is required, so a loopback install
never sees a login screen. Profile and career-fact corrections made during
onboarding are written to the API, and the review copy says plainly when a
write was not persisted.


## MCP integration (reference)

Standard MCP clients can use local stdio or opt-in authenticated Streamable HTTP through the existing API. Scoped tools support owned reads, durable discovery/campaigns, resume assistance and prepare-only human review. Optional fill-only assistance reuses an existing web-owned browser. Approval and submission remain human web actions.

See [client setup and rollback](mcp/integrations.md) and the [tested SDK/transport matrix](mcp/contracts.md). Hosted access uses an operator-configured existing OAuth/OIDC provider plus explicit account/client grants; it is disabled by default. Run `make test-mcp` for offline protocol checks or `make test-mcp-integration` with the migrated test database and Chromium.
