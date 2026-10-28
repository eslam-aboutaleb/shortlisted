# MCP migration plan for agent assistant integrations

Date: 2026-10-28
Status: Proposed implementation plan; no runtime changes made.
Task checklist: [todo.md](todo.md).

## Outcome and compatibility target

Expose the job hunting application as a reusable service that an external agent can discover and call through MCP. Preserve the React application for onboarding, review, account management, and browser handoffs. Reuse the existing backend rather than rebuild the product around a particular model or assistant.

“Any agent” means any client implementing a tested MCP protocol revision and supported transport. It does not mean every assistant product automatically accepts custom servers. Each host has its own connection, authentication, network, and feature restrictions. Publish a tested compatibility matrix with exact versions; describe untested clients as unverified.

The baseline must work with tools alone. Resources, prompts, progress notifications, elicitation, sampling, and protocol task extensions are optional enhancements, never requirements for completing a workflow. Agents without MCP can later use the existing REST API or a thin function-tool bridge with the same schemas and authorization.

## Repository findings

| Existing component | Migration implication |
| --- | --- |
| `backend/app/application/` use cases | Reuse discovery, matching, candidate, resume, and application behavior. |
| `backend/app/domain/capabilities/{models,registry}.py` | Reuse typed capability definitions and dispatch, but extend filtering and safe error reporting. `list_capabilities` currently ignores the execution context. |
| `backend/app/application/assistant/runtime.py` | Existing tool names and argument schemas are a starting point. Audit authority classifications before external exposure; do not copy blanket mutation classifications. |
| `backend/app/interfaces/api/routers/assistant_tools.py` | Existing handlers demonstrate tool-to-service mappings, but depend on FastAPI requests and sometimes call route functions directly. Extract reusable orchestration. |
| `backend/pyproject.toml` | Official SDK is pinned to `mcp==1.26.0`. Verify negotiated protocol support against actual target clients before deciding on an upgrade. |
| `backend/app/infrastructure/mcp/client.py` | Outbound MCP client, not an inbound server. Keep its endpoint restrictions separate from server transport configuration. |
| `frontend/src/lib/webmcp/tools.ts` | Read-only browser tools; an optional interface, not the external MCP server. |
| `scripts/mcp_job_server.py` | Sample-job testing fixture supporting a narrow JSON-RPC slice, not a production MCP implementation. |
| Application run registry in `routers/applications.py` | Live browser sessions belong to the API process and cannot be assumed transferable to a new MCP process or worker. |

## Architecture decisions

```text
External MCP client
  ├── stdio launcher ── authenticated internal API facade ──┐
  └── Streamable HTTP /mcp in the API process ──────────────┤
                                                          v
                                      Shared capability service / dispatcher
                                             ├── Candidate and job use cases
                                             ├── Resume and application use cases
                                             ├── Durable operation records / queue
                                             └── Existing managed browser owner

React UI ── existing REST endpoints ── shared orchestration and policy
```

1. Add `backend/app/interfaces/mcp/` for inbound protocol adapters, tool presentation, result translation, and a local launcher. Keep framework imports outside domain and application layers.
2. Extract reusable tool orchestration to `backend/app/application/capabilities/`, using injected repository, policy, queue, and provider ports. Build concrete services in the infrastructure composition root. A shared authenticated API facade serves the stdio launcher; it is not an arbitrary route proxy.
3. Mount HTTP MCP within the existing API lifespan so browser-owning code remains in its established process. The stdio launcher talks to that service instead of constructing a second browser runtime or direct database session. Initially document single-process browser ownership; do not enable arbitrary API replicas for browser actions.
4. Use the pinned official SDK to implement initialization, negotiation, discovery, calls, and transport behavior. Do not implement MCP by hand. Confirm SDK APIs locally and supported revisions in integration tests.
5. Treat tools as product operations, not one generic `execute_action` tool or a dump of all HTTP routes. One catalog defines schemas, authority, descriptions, and handler mappings for each transport.
6. Keep the internal assistant working during extraction. MCP calls concrete operations directly; it need not invoke an internal conversation loop or make an extra model call for deterministic reads.

## Tool catalog and delivery scope

Names below are proposed public contracts. Freeze them after the first compatibility checkpoint. Every list tool has bounded pagination; every object lookup checks ownership.

| Release | Tools | Behavior and authority |
| --- | --- | --- |
| A: local read access | `get_capabilities`, `get_profile`, `get_search_preferences`, `list_jobs`, `get_job`, `list_applications`, `inspect_application` | Scoped reads; profile defaults to minimal verified facts, with contact details and raw CV excluded. |
| B: discovery | `search_jobs`, `verify_job`, `create_campaign`, `list_campaigns`, `inspect_campaign`, `get_operation`, `cancel_operation` | Discovery and verification can make network calls, incur costs, and persist records. Require discovery scope and enforce existing limits. Campaign creation requires campaign write scope. Cancellation requires ownership and operation control authority. |
| C: preparation | `rate_resume`, `tailor_resume`, `prepare_application`, `get_application_review` | Preparation scopes, evidence checks, cost limits, and durable operation IDs. Tailoring creates a versioned artifact; it does not silently replace the original CV. |
| D: assisted browser | `start_application_fill`, `pause_application`, `resume_application` | Optional browser scope; managed browser ownership, exclusivity, stop controls, and explicit user handoff states. |

Do not expose `approve_application` or `submit_application` in these releases. The user reviews and submits through the established UI. A later submission API is separate scope requiring an approval grant bound to the exact application, answer/document revision, destination, expiry, and one-time use. A model-written approval boolean or a host's generic tool confirmation cannot issue that grant.

Settings changes, raw CV access, uploads, deletion, credential configuration, and administrator tools are outside the initial catalog. File intake stays in the UI initially. A later upload flow must use owned upload handles with limits and content validation, not arbitrary agent-supplied server filesystem paths.

## Contracts agents can depend on

- Tool inputs: JSON Schema with explicit required fields, bounded strings and arrays, validated identifiers, and rejection of unexpected fields. Identity and scopes come from the authenticated caller, never a `candidate_id` argument.
- Tool outputs: a common envelope with `schema_version`, `status`, `data`, `operation_id`, `warnings`, and a safe structured `error` when applicable. Define output schemas. Publish structured content and a concise equivalent JSON text fallback for clients that only consume text.
- Errors: distinguish invalid arguments, forbidden, not found, unavailable provider, rate limited, conflict, policy blocked, user action required, and uncertain outcome. Include stable codes, retryability, safe messages, and correlation IDs. Use MCP protocol errors for protocol failures and `isError` for tool execution failures. Represent normal queued/blocked workflow states explicitly rather than claiming completion.
- Scope enforcement: filter discovery by caller grants and check every call again immediately before execution. Recheck persisted connection permissions, stop state, exclusions, and budgets for consequential steps. Tool annotations describe behavior; they never authorize it.
- Idempotency: require a caller-supplied key for creation and expensive mutations. Atomically bind `(principal, tool, key)` to the normalized input hash and operation/result. Identical retries return the original record; a changed payload with the same key returns conflict. Retain records for a documented retry window. A timeout after an external side effect must be reconciled, not blindly replayed.
- Third-party job text is untrusted data. Keep it separate from tool instructions, preserve source/evidence references, and bound output sizes. Do not accept arbitrary browser scripts, shell commands, provider endpoints, or unrestricted fetch destinations.
- Versioning: negotiate MCP separately from product schema versions. Additive optional fields can remain compatible; breaking tool contracts require a migration period and versioned names or catalog version. Publish supported protocol revisions and transport combinations.

Example shape for an accepted discovery request (illustrative, not an implemented endpoint):

```json
{
  "schema_version": "1.0",
  "status": "queued",
  "operation_id": "op_123",
  "data": {"submitted": false},
  "warnings": [],
  "error": null
}
```

## Durable work and browser handoffs

Search, tailoring, and form filling must not depend on a client holding one request open. A start tool validates authority, reserves its idempotency record and budget, records work durably, and returns an operation ID. Reuse existing search/application records where sufficient; add a thin owned operation record where cross-workflow tracking is missing. Coordinate database commits and queue delivery through an outbox or equivalent recoverable enqueue mechanism.

Baseline states: `queued`, `running`, `needs_user_action`, `ready_for_review`, `succeeded`, `failed`, `cancelled`, and `uncertain`. These are operation states mapped explicitly to existing application states; they do not replace the domain state machine.

`get_operation` returns bounded progress, related IDs, safe error details, and an absolute configured UI URL where review or intervention is needed. `cancel_operation` requests cooperative cancellation and reports whether work has actually stopped. Cancellation does not undo completed side effects. Candidate-initiated background work continues after an MCP connection closes; document that behavior.

Browser ownership must be explicit. Initially reuse the single API browser owner and its locks. On restart, preserve durable records, mark lost live sessions as requiring recovery, and return an honest handoff state. Do not claim that a persisted operation means a browser is resumable. Login, MFA, CAPTCHA, unanswered questions, and existing LinkedIn manual handoffs remain visible user actions.

## Authentication and deployment

### Local stdio

Provide a documented command such as `uv run --project backend python -m app.interfaces.mcp` after implementation. The trusted user config supplies the backend URL and credential through the launch environment or OS credential store. Backend credentials are never tool arguments, result fields, or model context. In the existing local single-user mode, resolve the configured local candidate server-side and inherit loopback trust boundaries. Account mode requires a user-bound credential. Stdout carries only protocol messages; logs use stderr.

### Hosted Streamable HTTP

Expose an authenticated HTTPS `/mcp` endpoint. Implement MCP-compatible authorization discovery and OAuth with an established provider or library; do not equate the app's optional `X-API-Token` or opaque browser session with a complete interoperable OAuth service. Validate token issuer, audience/resource, expiry, and scopes. Bind credentials to a candidate and client grant; support revocation and minimal scopes. Do not forward third-party access tokens to job sources or expose source credentials.

Use protected resource metadata and the authorization flow required by the selected supported MCP revision. Validate Origin where applicable and enforce configured trusted hosts, payload limits, per-principal throttles, and provider budgets. Do not rely on CORS as authentication. Separate authentication of the caller from consent to provider egress and application submission.

Suggested scopes: `profile:read`, `jobs:read`, `discovery:run`, `campaigns:read`, `campaigns:write`, `applications:read`, `applications:prepare`, `resumes:read`, `resumes:prepare`, `operations:read`, `operations:control`, and optional `browser:assist`. The user grants an assistant a subset; no submission scope ships initially.

## Implementation sequence and checkpoints

1. **Contract and first read slice:** validate SDK/client negotiation; extract the profile/job read path; add shared authorization and expose tools through local stdio. Checkpoint: a real MCP client lists tools and reads only its candidate's data.
2. **Complete read surface:** application inspection, safe structured errors, pagination, scoped discovery, and result limits. Checkpoint: same authenticated result semantics through existing API and MCP.
3. **Durable discovery:** add operation tracking, replay protection, recoverable enqueue, discovery/campaign tools, status, and cancellation. Checkpoint: disconnect/retry/restart does not duplicate work or misreport completion.
4. **Preparation:** expose resume and application preparation with evidence checks and UI review links. Checkpoint: a supported agent can find a role and prepare a reviewable application without submitting it.
5. **Remote integration:** OAuth identity mapping followed by HTTP transport and live interoperability tests. Checkpoint: two independently implemented clients work and cross-account access is refused.
6. **Optional browser assistance:** exercise managed browser ownership and user handoffs. Checkpoint: fake ATS journey reaches review, and browser loss/restart yields recoverable user action.
7. **Documentation and rollout:** publish tested assistant configurations, deployment instructions, observability, and rollback controls. Declare support only for combinations actually exercised.

Detailed tasks and dependencies are in [todo.md](todo.md). Local read access is the first shippable milestone; hosted access and browser assistance are separate releases. Estimate calendar dates after the first compatibility slice establishes SDK and authentication effort.

## Validation and release criteria

- Protocol: SDK client exercises initialize, negotiated revision, tool discovery, calls, bad inputs, transport disconnects, and output schemas over each released transport.
- Identity: tests cover another candidate's job, operation, resume, campaign, and application IDs; expired/revoked grants; scope removal between discovery and execution; and shared-process credential isolation.
- Reliability: concurrent duplicate keys, conflicting payloads, enqueue failure, worker crash, restart, cancellation races, provider timeout, and uncertain side effects.
- Workflow: external client searches, inspects evidence, tailors a resume, prepares an application, and opens a usable review URL. Browser release additionally exercises fake ATS, sign-in interruption, session loss, and review gating.
- Privacy: verify redaction of tokens, contact details, CV text, cookies, and answer text in telemetry; only explicitly scoped profile/document data reaches a client. Bound output and artifact access.
- Compatibility: test at least two independent MCP client implementations. Publish exact client/SDK versions, tested date, transport, auth method, and known limitations. Tool-only clients complete the baseline; unsupported clients receive setup guidance rather than a compatibility claim.
- Repository checks during implementation: focused unit/API tests, relevant PostgreSQL/Redis integration tests, browser tests only for browser changes, then `make lint`, `make typecheck`, and `make contracts`. Add a focused MCP CI target; do not require live job providers or paid LLM calls for the default gate.

## Operations, rollout, and rollback

Ship MCP behind disabled-by-default inbound feature flags with separate read, discovery, preparation, and browser controls. These are new server flags, distinct from existing outbound MCP-source settings. Enable one local candidate first, then a small authenticated remote pilot, then broader support after the compatibility gate.

Track bounded metrics for tool name, outcome, latency, queue delay, and rate-limit events. Keep principal identifiers and operation IDs in protected audit records/traces rather than unbounded metric labels. Audit each mutation with caller/client, tool, related record IDs, decision, and correlation ID, without raw CVs or credentials.

Rollback disables new MCP calls and revokes grants as needed. Let already accepted work finish or cancel it through the existing stop policy; disabling a route does not stop a browser already running. Retain compatible operation/audit records and preserve the web app. Prefer additive migrations and document reversal limitations.

## Decisions to confirm during implementation

- Exact first assistant/client versions and their accepted protocol revisions.
- Hosted OAuth provider and external identity-to-account linking policy.
- Artifact delivery and retention limits, operation retention, and idempotency window.
- Whether future deployment requires multiple browser owners; that requires explicit routing/ownership infrastructure beyond the initial single-process design.
- Whether a non-MCP function-tool bridge has a concrete consumer. Defer it until needed; the shared contracts keep the option available.

These choices do not block the contract and local read slice. No implementation or deployment is authorized by this plan document itself.

## Review addendum (2026-10-28)

Strengths to keep: tools-only baseline, no submit/approve tool, server-side identity, idempotency, durable operations, honest compatibility claims.

Enhancements adopted (tracked in [todo.md](todo.md)):

1. **SDK version decision is now urgent.** The repo pins `mcp==1.26.0`, but the latest official release is `v2.3.0` (2026-10-02), and the upstream `examples/` tree now contains `mcpserver/` alongside `servers/`. Task 1 must decide 1.26 vs 2.x before any code is written: diff the server/auth API, supported protocol revisions, and migration notes. Do not copy snippets from blog posts or search results; some show `JWTVerifier` imports from `mcp.server.auth.providers`, which was not verified against the official SDK. Use the SDK's own auth examples (`examples/servers/simple-auth`).
2. **Tool annotations and titles.** Set `readOnlyHint`, `destructiveHint`, `idempotentHint`, and `openWorldHint` per tool (for example `search_jobs` is open-world; `list_jobs` is read-only). Hints are UX only and never authorize.
3. **Prompt-injection fixtures.** Add hostile job descriptions (instructions to reveal the CV, call other tools, change preferences) to the test corpus for `get_job`, `verify_job`, and `tailor_resume`. Return job text inside a clearly delimited, size-capped field.
4. **Inspector and conformance tooling.** Use MCP Inspector for manual checks and a scripted SDK client for CI. Run the same suite against stdio and HTTP.
5. **Source terms of service.** Scraping LinkedIn or reusing a logged-in session can breach site terms and trigger account bans. Keep LinkedIn as manual handoff (existing behavior); do not add session-cookie scraping tools. Prefer official feeds, public ATS APIs (Greenhouse, Lever, Ashby), and aggregators.
6. **Dedup and application history.** Reference projects all track "already applied/seen". Verify that `search_jobs` results include `already_seen` and `already_applied` flags from existing records so agents do not re-prepare duplicates.
7. **Stateless HTTP.** Evaluate the SDK's stateless Streamable HTTP mode versus sessions. Operations are durable by design, so stateless mode is preferable and eases multi-replica API deployment for non-browser tools.
8. **Dry-run parity.** Browser assistance (Release D) gets a `dry_run` mode that fills and stops at review, mirroring what ApplyPilot and career-ops do. It is the only mode shipped.

## Open-source references

Existence, license, and activity checked via the GitHub API on 2026-10-28. Treat these as design references; none is a dependency. Review licenses before copying any code.

### Protocol and platform (primary, authoritative)

| Repo | License | Use it for |
| --- | --- | --- |
| [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk) (24.7k★, v2.3.0) | MIT | Server, stdio, Streamable HTTP, auth. See `examples/servers/simple-auth`, `simple-streamablehttp`, `simple-streamablehttp-stateless`, `simple-pagination`, `structured-output-lowlevel`, `everything-server`. |
| [modelcontextprotocol/servers](https://github.com/modelcontextprotocol/servers) (91.6k★) | per-server | Naming, schema, and annotation conventions in reference servers. |
| [PrefectHQ/fastmcp](https://github.com/PrefectHQ/fastmcp) (28.2k★) | Apache-2.0 | Higher-level patterns: auth providers, composition, test client. Optional; the plan stays on the official SDK unless Task 1 finds a reason. |

### Job-search MCP servers (closest functional peers)

| Repo | License | Take | Avoid |
| --- | --- | --- | --- |
| [HireBridge/jobops](https://github.com/HireBridge/jobops) (1★) | MIT | Whole-loop tool set (scan, evaluate, tailor, track) to compare against Releases A to C. | Tiny project; no evidence of hardening. |
| [godikemahesh/smart-job-apply-mcp](https://github.com/godikemahesh/smart-job-apply-mcp) (1★) | MIT | SQLite dedup of applications; form field mapping ideas. | Autonomous submit across 8 sites, persistent cookies. Conflicts with this plan's review gate. |
| [pulkit017/job-apply-mcp](https://github.com/pulkit017/job-apply-mcp) (4★) | none stated | Title gating and skill-match scoring ideas only. | No license: do not copy code. |
| [stickerdaniel/linkedin-mcp-server](https://github.com/stickerdaniel/linkedin-mcp-server) (4k★) | Apache-2.0 | Mature example of local-session MCP, tool descriptions, and setup docs for several clients. | Its scraping approach carries the ToS risk above. |
| [rotsl/resume-tailor](https://github.com/rotsl/resume-tailor) (4★) | MIT | Resume/cover letter artifact flow. | Weaker evidence checks than this plan requires. |
| [Sakshee5/JobApply-MCP-Server](https://github.com/Sakshee5/JobApply-MCP-Server) (7★) | none stated | Minimal PDF parse and tailor example. | Stale (2025-05); no license. |

### Job-application agents (workflow and safety patterns)

| Repo | License | Take |
| --- | --- | --- |
| [career-ops-hq/career-ops](https://github.com/career-ops-hq/career-ops) (78k★) | MIT | Human-in-control model (assists, user submits), 1 to 5 scoring, ATS-safe resume output, portal scan configuration. Closest philosophy to this plan. |
| [Pickle-Pixel/ApplyPilot](https://github.com/Pickle-Pixel/ApplyPilot) (1.8k★) | **AGPL-3.0** | Pipeline staging (discover, score, tailor, apply) and `--dry-run`. Study only; do not copy AGPL code into this repository. |

Star counts are popularity, not quality. Small repos are listed for feature comparison only.

## Protocol references

Use these as protocol references, not as evidence that every target client supports a feature. The versioned pages below are a reference baseline; verify revision negotiation against the installed SDK and intended clients before implementation.

- [Official Python SDK](https://github.com/modelcontextprotocol/python-sdk): SDK and server/client implementation guidance.
- [MCP tools, revision 2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/server/tools): discovery, schemas, calls, results, and errors.
- [MCP authorization, revision 2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization): HTTP authorization and discovery; stdio credential separation.
- [Official SDK transport guidance](https://ts.sdk.modelcontextprotocol.io/server): local stdio and remote Streamable HTTP deployment patterns.
