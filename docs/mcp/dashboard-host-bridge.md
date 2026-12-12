# Automatic dashboard connection to Codex

The dashboard can wake a dedicated Codex session when the user clicks Search
or saves configuration. It does not attempt to inject messages into an existing
Codex Desktop chat. MCP alone does not schedule an idle host turn.

The local bridge runs `codex exec` and resumes the same persisted session for
subsequent notifications. It uses Codex's existing login; no separate model API
key is required. Configure the `shortlisted` MCP server in Codex first (see
[integrations](integrations.md)), including `profile:read`. Install the Codex CLI
and log in, run migrations, then configure the backend:

```dotenv
APP_HOST_BRIDGE__ENABLED=true
APP_HOST_BRIDGE__COMMAND=codex
APP_HOST_BRIDGE__CWD=/absolute/path/to/shortlisted
APP_HOST_BRIDGE__POLL_SECONDS=3
APP_HOST_BRIDGE__TIMEOUT_SECONDS=180
```

Restart the API. The bridge is opt-in and restricted to local single-user mode.
The executable and working directory are operator configuration, never values
supplied by a job page or the dashboard. Other hosts can use the candidate-scoped
`get_dashboard_updates` MCP tool, but this automatic dispatcher currently targets
Codex. The bridge enables only that read tool in its Codex connection.

## What is communicated

Search clicks retain their per-search overrides and idempotency key. Shortlisted
starts the actual discovery run; Codex observes it without starting a duplicate.
The host reads saved search preferences, their version, standing answers and
recent changes once, then returns a short acknowledgement. No application is
submitted or CV edited by this notification handler.

Saved search settings, standing answers, profile facts, CV changes, automation
policy, campaigns, connection setup, feed/MCP options, grants, LinkedIn session
changes and job preference decisions are recorded. Failed validation does not
become an accepted configuration change. A failed search request is reported as
such, without automatically repeating it.

Configuration values are bounded. Credential-bearing connection, options, grant
and browser-session payloads are omitted entirely; other payloads redact secret
keys recursively. Upload bytes and full CV/job text are not repeated in prompts.
Notifications arriving together are batched (at most 20); the dedicated session
is reused. Existing Codex context and model usage still apply; this is not a
claim that waking Codex is token-free.

## Delivery and recovery

The database records an intent before the dashboard mutation. Only an accepted
response makes configuration delivery eligible. If the API crashes between
saving and confirming delivery, an `awaiting_result` record remains for
reconciliation, rather than silently disappearing or being blindly replayed.
Duplicate search clicks with the same idempotency key share one event.

The dashboard shows pending/running/acknowledged delivery and failures. A record
is acknowledged only after Codex successfully calls the context tool and
completes its response. Failures and stale interrupted turns are recorded; they
are not automatically replayed. New pending actions continue independently.
This is delivery acknowledgement, not proof that external job sources completed
successfully. Search activity remains the authoritative execution result.

`GET /api/host-bridge` returns the authenticated candidate's recent receipts.
`get_dashboard_updates` returns the same candidate's context to a host with the
profile read grant. The inbox survives API restarts; credentials remain in trusted
runtime configuration. Migration `0038_dashboard_host` creates the inbox and
session binding tables.
