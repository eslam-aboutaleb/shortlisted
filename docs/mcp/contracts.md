# MCP server contracts (Release A: local read access)

Status: implemented for the local stdio read slice. Plan: [tasks/plan.md](../../tasks/plan.md).

## Protocol baseline (task 1 decision)

| Item        | Value                                                                |
| ----------- | -------------------------------------------------------------------- |
| SDK         | official `mcp==1.30.0` (pinned in `backend/pyproject.toml`)          |
| Server API  | `mcp.server.lowlevel.Server` (dynamic, scope-filtered tool list)     |
| Transport   | stdio only. Streamable HTTP is a later release                       |
| Verified by | `tests/integration/test_mcp_stdio.py` (real subprocess + SDK client) |

**Decision: retain patched 1.30.0 and the existing 1.x client/server API.** It fixes the advisories in the inherited 1.26.0 pin without changing the outbound MCP integration. Installed protocol support and observed Python/TypeScript clients are recorded below. Re-evaluate SDK migration before hosted HTTP/OAuth exposure.

## Launch

```bash
# 1. Enable the inbound facade on the backend (disabled by default)
export APP_MCP_SERVER__ENABLED=true
export APP_MCP_SERVER__SCOPES='["jobs:read"]'   # add "profile:read", "applications:read" to opt in

# Start the existing API with these settings, then configure the client launcher.
make dev-api

# In the client launch configuration (a separate process):
uv run --project backend python -m app.interfaces.mcp
```

Launcher environment (trusted user config; never tool arguments):

| Variable                    | Meaning                                                     |
| --------------------------- | ----------------------------------------------------------- |
| `JOB_AGENT_MCP_BACKEND_URL` | Backend base URL, default `http://127.0.0.1:8000`           |
| `JOB_AGENT_MCP_API_TOKEN`   | Value of `APP_AUTH__API_TOKEN`, if the backend requires one |

Stdout carries protocol messages only; logs go to stderr.

Example client config (no secrets committed):

```json
{
    "mcpServers": {
        "job-hunting-assistant": {
            "command": "uv",
            "args": [
                "run",
                "--project",
                "backend",
                "python",
                "-m",
                "app.interfaces.mcp"
            ],
            "env": { "JOB_AGENT_MCP_API_TOKEN": "<set locally>" }
        }
    }
}
```

## Tools

| Tool                     | Scope               | Behaviour                                                                                 |
| ------------------------ | ------------------- | ----------------------------------------------------------------------------------------- |
| `get_capabilities`       | none                | Granted scopes and visible tool names                                                     |
| `list_jobs`              | `jobs:read`         | Bounded page (`limit` 1-50), opaque `cursor`, optional `search`                           |
| `get_job`                | `jobs:read`         | One owned job; description capped at 8000 chars and marked untrusted                      |
| `get_search_preferences` | `profile:read`      | Saved search filters and exclusions                                                       |
| `get_profile`            | `profile:read`      | Approved evidence-backed fact IDs/categories; scoped cursor and 1–50 limit; no free text |
| `list_applications`      | `applications:read` | Bounded page, opaque `cursor`                                                             |
| `inspect_application`    | `applications:read` | Owned status and bounded job labels/times; optional absolute UI review URL                                            |

All tools are read-only. There are no mutation, approval, or submission tools. Inputs reject unknown fields, and identity is never an argument.

## Result envelope

```json
{
    "schema_version": "1.0",
    "status": "succeeded|failed",
    "data": {},
    "operation_id": null,
    "warnings": [],
    "error": null
}
```

Results are delivered as `structuredContent` plus an equivalent JSON text block. Tool failures set `isError: true`.

Error codes: `invalid_arguments`, `forbidden`, `not_found`, `unavailable`, `rate_limited`, `conflict`, `policy_blocked`, `user_action_required`, `uncertain_outcome`, `internal_error`. Each carries `retryable` and a `correlation_id`; messages never include provider errors, tokens, or CV text. A hidden or ungranted tool is reported as `not_found`.

## Annotations

`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint` are set per tool. They describe behaviour only and never authorize it: scope is re-checked on every call.

## Backend facade

`GET /api/mcp/v1/tools` and `POST /api/mcp/v1/tools/{name}` on the existing API (existing auth). The facade serves only registered catalog tools, reads grants from settings on each request, and returns 404 while disabled. Settings: `APP_MCP_SERVER__ENABLED`, `__READ_ENABLED`, `__SCOPES`, `__UI_BASE_URL`.

## Verified implementation and remaining work

Job list/detail and application list/detail use application services shared with REST and the internal assistant where those operations exist. PostgreSQL tests verify ownership, cursor resumption, changed-filter refusal and secret exclusion. The profile query selects only approved evidence references/categories with a SQL limit. Preferences reuse the existing application settings use case.

Local scopes are deployment settings for the existing authenticated candidate, rechecked on every call. Per-client grants, hosted OAuth/OIDC and HTTP transport remain pending. The external dispatcher is distinct from the legacy internal capability registry; its annotations do not grant authority. Browser-assistant product setup, remote identity and durable discovery/preparation workflows are unverified and remain unchecked in the task plan.

The launcher accepts only names in the registered catalog before constructing a backend HTTP path. Unregistered names, including path traversal strings and submission attempts, make zero authenticated backend requests. Job description/requirements/skills are returned in a bounded `untrusted_content` object; source URL credential query keys and userinfo are omitted.

Job listing uses one transport-neutral owned read service from REST, the internal assistant and MCP. PostgreSQL tests verify identical REST/assistant results, complete MCP pagination, foreign-record exclusion, REST resumption of MCP cursors, and refusal when filters change. Existing salary-filter and fit-score API tests remain green (35 focused checks; 2 shared SQL contracts).

Operation identity is persisted in migration 0026 using PostgreSQL key uniqueness, row locks for renewal and revision-based writes. In-memory and SQL tests cover replay, changed-payload conflicts, restart, cancellation races and retention. Active and uncertain operations retain identity beyond the key window; uncertain outcomes require reconciliation and are not marked retryable. Confirmed terminal keys may renew without deleting prior results. This storage is not yet connected to durable queue dispatch or exposed mutation tools. Migration upgrade, repeated upgrade, downgrade to 0025 and re-upgrade pass locally.

Application listing and inspection share application services across transports. MCP projects only bounded public status/title/company/timestamps and an optional configured absolute review URL; it excludes submission tokens, provider error text and confirmation evidence. A PostgreSQL contract verifies owned pagination and REST cursor resumption, foreign/missing denial and secret exclusion. Existing application/assistant checks: 125 pass; malformed review origins are omitted. The web UI already supports `/applications/{id}` review routes.

`get_profile` returns approved, evidenced fact IDs and categories only. Titles, descriptions, contact fields, raw CV and evidence text are not selected by the SQL query. Its 1–50 item pages bind cursors to the candidate and filter approvals/evidence before limiting. A PostgreSQL test covers two pages, withheld/unevidenced/foreign facts, absent profile and cross-candidate cursor refusal.


## Verified local clients and protocol baseline

| Client | Runtime observed locally | Transport | Negotiated revisions | Verified flow |
| --- | --- | --- | --- | --- |
| Python `mcp==1.30.0` | Python 3.12.12 | stdio | 2024-11-05, 2025-03-26, 2025-06-18, 2025-11-25 | initialize, scoped catalog, harmless capability call |
| TypeScript `@modelcontextprotocol/sdk==1.32.2` | Node 26.11.1 | stdio | 2025-11-25 | catalog, list/detail reads, malformed-input refusal, submission refusal |

The two implementations use the real launcher and authenticated fixture facade. All ten stdio checks pass locally. This verifies MCP contracts independent of an assistant provider; no individual assistant product or hosted OAuth flow is certified yet. CI installs the separately locked TypeScript client before backend tests (Node 22); that runtime still requires the PR's CI result. Setup: `npm ci --prefix tests/mcp_clients --ignore-scripts`, then the existing `make test-mcp` target or the stdio pytest module.

Official SDK examples reviewed at tag `v1.30.0`:

- [Authentication/resource server](https://github.com/modelcontextprotocol/python-sdk/tree/v1.30.0/examples/servers/simple-auth): separate authorization and protected resource servers; validated resource audience, token expiry and scopes. Our hosted implementation must additionally bind candidates and revocable client grants, require resource validation, and avoid echoing provider exceptions.
- [Stateless Streamable HTTP](https://github.com/modelcontextprotocol/python-sdk/tree/v1.30.0/examples/servers/simple-streamablehttp-stateless): one SDK session manager in the application lifespan, stateless request handling and explicit shutdown. Wildcard example CORS will not be adopted for hosted exposure.
- [Pagination](https://github.com/modelcontextprotocol/python-sdk/tree/v1.30.0/examples/servers/simple-pagination): catalog pagination differs from application data cursors. The current seven-tool scoped catalog fits one page; job/application/profile cursors bind their owned data query rather than inheriting the example's offsets.

These are design references; no upstream implementation source was copied. The Python SDK repository has 24,699 stars and the TypeScript SDK repository has 13,673 (checked 2026-10-28). The reviewed Python tag and installed TypeScript package 1.32.2 carry MIT licenses; the current TypeScript repository documents an Apache-2.0/MIT licensing transition in its LICENSE. Both meet the requested 1,000-star threshold. The separate client fixture adds no production frontend dependency.

The dispatcher caps returned data at 128 KiB of UTF-8 JSON, refusing oversized output without returning a partial payload. Free text has separate field limits; the launcher additionally bounds the full HTTP response at 1 MiB.

Migration 0027 stores a JSON snapshot of command arguments atomically with operation identity and adds indexed worker leases. Concurrent claims use SKIP LOCKED and are restricted to a supplied internal handler allowlist. Expired running leases become uncertain, preventing duplicate effect execution; late worker revisions cannot overwrite recovery. Twenty-seven operation checks pass, including restart/claim concurrency. Celery polling, real workflow handlers and effect checkpoints remain pending. Disable new acceptance and drain/reconcile queued/running work before downgrading 0027, because downgrade removes stored commands and leases.

Checkpoint A is also verified against real PostgreSQL through the real stdio launcher using both independent clients: each lists the owned job, inspects it and refuses a foreign candidate ID. This goes beyond the harmless fake-handler protocol fixture. The current full unit/contract gate passes 3,914 checks, with 4 skips and 8 expected failures.
