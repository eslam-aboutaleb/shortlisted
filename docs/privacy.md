# Privacy and security

## Local-first by default

Everything runs on your machine. The API binds to loopback and refuses a
non-loopback address unless `APP_SERVER__ALLOW_REMOTE_BIND=true` is set
explicitly. There is no hosted service, no account, and no telemetry endpoint.

## What is stored, and how

| Data | Where | Protection |
| --- | --- | --- |
| CV, profile, answers | PostgreSQL | AES-256-GCM at rest; master key from the OS keychain or `APP_SECURITY__MASTER_KEY` |
| Session cookies | PostgreSQL | encrypted the same way |
| Job postings, applications, audit rows | PostgreSQL | plain rows; they are the working data |
| Caches, locks, queue | Redis | not durable by design; losing it loses no committed state |

A ciphertext names the key generation it was sealed under, so rotating the
master key does not orphan what is already stored.

## What leaves the machine

Only what you switch on:

- **Job sources.** Fetching a board sends the board the query you asked for. No
  link a search provider hands back is ever fetched.
- **The host agent.** It reads the batch you asked it to judge and returns
  verdicts. It sees the postings and the CV facts the tool contract exposes, not
  your stored answers.
- **A language model**, only when `APP_LLM__API_KEY` is set and the gateway is
  configured for it. Egress is explicit and shown in the UI. The plugin does not
  need it: searching, preparing and reviewing all work without a model key.
- **Employer sites**, when you ask for a form to be prepared or submitted.

## The browser

Playwright Chromium with a dedicated profile: no stealth or fingerprint
plugins, no proxy rotation, no personal profile, downloads disabled. An egress
allow-list is evaluated before any request — non-http(s) schemes, link-local and
cloud-metadata addresses, loopback, RFC1918 and anything unlisted are refused,
with loopback granted per port rather than per host so a job page cannot reach
this app's own Postgres.

CAPTCHA, login and MFA are handed to you in a visible window. They are never
solved, bypassed or sent to a solver service.

## Compliance boundaries for discovery

Enforced in code, not in a policy document:

- per-domain `robots.txt` decisions, surfaced in the UI;
- conservative rate limits;
- no login or session reuse, no stealth plugins, no proxy rotation, no
  CAPTCHA/MFA bypass.

An override is possible but writes an audit row attributing the ToS decision to
you. The LinkedIn automation opt-in described in
[features.md](features.md#linkedin) is the one exception to "no login/session
reuse", and it is exactly that — an explicit operator opt-in, documented where
it is set (the `ComplianceSettings` field carries the risk note) and in the
app's Settings page, scoped to a single source and to nothing else.

## Metrics

Prometheus carries the compliance decision as a _bounded_ label: the two
counters (`jobagent_compliance_decisions_total`,
`jobagent_compliance_overrides_total`) are labelled with the registrable
`domain`, not the raw host, so the series count cannot grow with the web. A
dashboard that grouped either of them by `host` must be rewritten to `domain` —
a query selecting the old label returns nothing rather than erroring. The full
host stays in the log line and the span.

## Errors and logs

Every API failure is an RFC 7807 problem detail with a stable `code`. Tokens,
keys and cookies are redacted by the logging pipeline, and a test asserts the
redaction patterns stay covered.
