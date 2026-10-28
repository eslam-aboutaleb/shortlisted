# MCP server contracts (Release A: local read access)

Status: implemented for the local stdio read slice. Plan: [tasks/plan.md](../../tasks/plan.md).

## Protocol baseline (task 1 decision)

| Item        | Value                                                                |
| ----------- | -------------------------------------------------------------------- |
| SDK         | official `mcp==1.30.0` (pinned in `backend/pyproject.toml`)          |
| Server API  | `mcp.server.lowlevel.Server` (dynamic, scope-filtered tool list)     |
| Transport   | stdio only. Streamable HTTP is a later release                       |
| Verified by | `tests/integration/test_mcp_stdio.py` (real subprocess + SDK client) |

**Decision: use patched 1.30.0 on the maintained 1.x API.** Security advisories affecting 1.26.0 were fixed by 1.30.0. The inherited stdio suite passes all 36 tests against this pin. Upstream `v2.3.0` exists, but no target client currently requires it, and the 2.x server and auth APIs have not been compared against this code. Re-evaluate before the hosted HTTP/OAuth release (plan task 13/14). Exact client versions and negotiated protocol revisions are **not yet recorded**: that remains open until a real assistant is connected (Checkpoint A).

## Launch

```bash
# 1. Enable the inbound facade on the backend (disabled by default)
APP_MCP_SERVER__ENABLED=true
APP_MCP_SERVER__SCOPES='["jobs:read"]'   # add "profile:read", "applications:read" to opt in

# 2. Point an MCP client at the launcher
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
| `get_profile`            | `profile:read`      | Only evidence-backed career facts approved for applications; no contact details or raw CV |
| `list_applications`      | `applications:read` | Bounded page, opaque `cursor`                                                             |
| `inspect_application`    | `applications:read` | Id, job id and status of one owned application                                            |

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

## Known limitations and deviations from the plan

- Job detail uses the shared `application/job/read.py` service, verified through REST and MCP against PostgreSQL. List/profile/application orchestration extraction and internal assistant reuse are in progress.
- The legacy `CapabilityRegistry.list_capabilities` still ignores the execution context. External callers use `ExternalDispatcher`, which does filter by scope (plan task 3, partially done).
- Scopes are static settings for the local single candidate. Per-client grants arrive with hosted OAuth.
- Review URLs are not returned yet: the frontend has no application-review route to link to.
- The four tools added after Release A's first slice (profile, preferences, applications) are covered by dispatcher/scope unit tests only; their handlers have not been run against Postgres because no database was available.
- Not yet covered: cross-candidate isolation tests against Postgres, real-assistant verification, pagination stability tests.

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

These are design references; no upstream implementation source was copied. The official Python and TypeScript SDK repositories use MIT licenses and both exceed the requested 1,000-star threshold (counts checked on 2026-10-28). The separate client fixture adds no production frontend dependency.
