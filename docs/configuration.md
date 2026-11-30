# Configuration and secrets

**Nothing here is required from a user.** Environment variables carry secrets
and infrastructure only. Plain on/off options — the free job feeds, the scopes
an agent connection holds — are switches on the dashboard's Settings page,
stored in the database. The free job sources (Remotive, Arbeitnow, Remote OK,
Himalayas, We Work Remotely, and the experimental Wuzzuf and Bayt) and the local
MCP connection are on by default.

## Environment variables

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

Every setting the application reads is listed in
[`.env.example`](../.env.example), with its default and a one-line note. Copy it
to `.env` and change what you need; `.env` is gitignored and must never be
committed.

## Ports

`make up` publishes PostgreSQL on 5432 and Redis on 6379. If a native Postgres
or another project already holds either port, change `POSTGRES_PORT` and
`REDIS_PORT` in `.env` and the matching `APP_DATABASE__*` and `APP_REDIS__*`
URLs — the two must agree.

The API listens on loopback only (`127.0.0.1:8000`), and the dev dashboard on
5173. `APP_SERVER__CORS_ORIGINS` must contain the dashboard origin.

## Site credentials

The plugin never needs your job-site passwords. A CAPTCHA, login or security
code on an employer page is handed to you and never solved or bypassed.

The code contains an encrypted credential store for employer logins
(AES-256-GCM, bound to account and host, never returned or logged); no screen or
tool writes to it today.

The LinkedIn source is an explicit opt-in: its session endpoint opens a browser
on a local profile for you to sign in yourself and stores no password. Its
consequences are spelled out in [features.md](features.md#linkedin).

## Secrets at rest

- CVs, answers and cookies are encrypted with AES-256-GCM under a master key
  that comes from the OS keychain in `local` or `APP_SECURITY__MASTER_KEY`
  elsewhere.
- A ciphertext records the key generation it was sealed under, so rotating the
  master key does not orphan what is already stored.
- Logs are redacted: tokens, keys and cookies are masked by the logging
  pipeline, and a test asserts the redaction patterns stay covered.
