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

## User guide

### 1. Install

You need Python 3.12 (managed by `uv`), Node 22, pnpm 9+ and Docker Desktop
(PostgreSQL 16 with pgvector, and Redis). See [Requirements](#requirements).

```bash
git clone https://github.com/eslam-aboutaleb/job-hunting-assistant.git
cd job-hunting-assistant
bash scripts/bootstrap.sh      # toolchain and dependencies
make up                        # PostgreSQL and Redis
cp .env.example .env           # edit it: master key, optional search key
make migrate
```

### 2. Run

```bash
make dev        # API on :8000, worker, scheduled discovery, UI on :5173
```

Open http://localhost:5173. On a loopback install there is no login screen.
No model key is required on the server: searching, screening, rating, answers
and preparation are either deterministic or evaluated by the agent you connect
(see step 3). Job discovery from your own search provider is optional; set
`APP_DISCOVERY__WEB_SEARCH_ENABLED=true` and `APP_DISCOVERY__SERPAPI_API_KEY`.

### 3. Connect an agent (MCP)

The assistant is an MCP server. Any MCP client that supports tool calling can
drive it, including small models: the server holds the workflow, the
eligibility checks and the submission rules, and the host only calls tools and
writes answers. Start the API with the MCP facade on:

```bash
export APP_MCP_SERVER__ENABLED=true
export APP_MCP_SERVER__DISCOVERY_ENABLED=true
export APP_MCP_SERVER__PREPARATION_ENABLED=true
export APP_MCP_SERVER__WORKER_ENABLED=true
export APP_MCP_SERVER__SCOPES='["jobs:read","operations:read","discovery:write","resumes:write","applications:prepare","applications:read","applications:write"]'
make dev-api
```

Then point the client at the stdio server (full example, hosted HTTP and the
scope list are in [docs/mcp/integrations.md](docs/mcp/integrations.md)):

```json
{ "mcpServers": { "job-hunting-assistant": {
  "command": "uv",
  "args": ["run", "--project", "/absolute/path/job-hunting-assistant/backend", "python", "-m", "app.interfaces.mcp"],
  "env": { "JOB_AGENT_MCP_BACKEND_URL": "http://127.0.0.1:8000" }
} } }
```

Ask the agent to call `get_capabilities` first. It lists the tools it can see
and the ones it is missing a grant for. The autopilot order is
`search_jobs`, `screen_jobs`, `submit_rating`, `prepare_application`,
`submit_answers`, `answer_pending_questions`, `get_apply_route`,
`open_application`. Host requirements and measured size budgets are in
[docs/mcp/host-requirements.md](docs/mcp/host-requirements.md).

### 4. Onboarding

The first visit starts an eight-step wizard: upload your CV, then target
roles, locations and remote type, salary, per-cycle application cap, excluded
companies and filters. A review screen shows the whole draft before anything
runs. Remote jobs are never dropped by screening.

### 5. Review before submit

An application is prepared to `READY_FOR_REVIEW` and stops. Open
**Applications**, pick one, and read every answer next to the evidence from
your own CV. Nothing is submitted until you press Submit. If an employer form
shows a CAPTCHA, login or security code, the assistant fills what it can,
stops before submitting, and hands the page to you. It never solves or bypasses
one.

### 6. Standing answers

Questions that employers ask again and again (work authorization, gender,
languages, degree grades, salary) are stored once as **standing answers**.
Edit them on the dashboard, in **Answer bank**, or let the agent record a fact
you state in chat. Values you type are never overwritten by values derived
from your CV. Anything the assistant cannot answer from a recorded fact or your
CV is listed as a pending question, asked once, and remembered. It never
invents a value.

### 7. Troubleshooting

| Symptom | Fix |
| --- | --- |
| `make up` fails: port 5432 or 6379 in use | Change `POSTGRES_PORT` / `REDIS_PORT` in `.env` and the matching `APP_DATABASE__*` / `APP_REDIS__*` URLs. |
| `bootstrap.sh --check` reports a missing tool | Install the named tool (Python 3.12 via `uv`, Node 22, pnpm via `corepack`) and re-run it. |
| API refuses to start on a non-loopback host | Set `APP_SERVER__ALLOW_REMOTE_BIND=true` only if you mean it. |
| MCP client sees no tools | Check `APP_MCP_SERVER__ENABLED=true`, the scopes list, and that `JOB_AGENT_MCP_BACKEND_URL` points at the running API. |
| A tool call returns `invalid_arguments` | The arguments did not match the tool schema; nothing was saved. Call the tool again with valid arguments. |
| Search or an operation never finishes | Start the Celery worker and beat (`make dev` does); queued MCP operations are polled by the worker. |
| No jobs found | Enable web search and set a search key (step 2), or import a job by URL. |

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

**Human-in-the-loop.** The default mode is `PREPARE_ONLY`: the pipeline
prepares an application to `READY_FOR_REVIEW` and stops. There is no
autonomous-submission code path. Per-cycle caps (discover/shortlist/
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

## Requirements

| Tool           | Version    | Notes                                         |
| -------------- | ---------- | --------------------------------------------- |
| Python         | 3.12       | managed by `uv`; do not use the system Python |
| Node           | 22 LTS     | for `frontend/`                               |
| pnpm           | 9+         | via `corepack`                                |
| Docker Desktop | any recent | provides PostgreSQL 16 + pgvector and Redis   |

## Quick start

```bash
git clone https://github.com/eslam-aboutaleb/job-hunting-assistant.git
cd job-hunting-assistant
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

Frontend browser targets, production fixture isolation and regression coverage
are documented in [frontend/TESTING.md](frontend/TESTING.md).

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
docs/             api and mcp contracts, mcp client setup, host requirements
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

See [`JOB_AGENT_PLAN.md`](JOB_AGENT_PLAN.md) for the plan, the traceability to
issues, and the hazards recorded while building this.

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

## License

This software is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE).

Commercial use, including incorporation into commercial products or services, requires a separate commercial license from the copyright holder, except for purposes expressly permitted by the license (including its Noncommercial Organizations provision). Noncommercial use, modification, and redistribution are permitted subject to the full license terms.

For commercial licensing, contact [eslam-aboutaleb](https://github.com/eslam-aboutaleb).

Third-party dependencies and separately identified third-party code retain their own licenses. This license applies only to rights the copyright holder is entitled to license. Previously granted licenses for earlier versions are not revoked by this change.

## MCP integration

Standard MCP clients can use local stdio or opt-in authenticated Streamable HTTP through the existing API. Scoped tools support owned reads, durable discovery/campaigns, resume assistance and prepare-only human review. Optional fill-only assistance reuses an existing web-owned browser. Approval and submission remain human web actions.

See [client setup and rollback](docs/mcp/integrations.md) and the [tested SDK/transport matrix](docs/mcp/contracts.md). Hosted access uses an operator-configured existing OAuth/OIDC provider plus explicit account/client grants; it is disabled by default. Run `make test-mcp` for offline protocol checks or `make test-mcp-integration` with the migrated test database and Chromium.
