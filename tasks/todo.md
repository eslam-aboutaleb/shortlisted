# MCP migration implementation checklist

> Progress (2026-10-28): implementation is in progress. The inherited local stdio/dispatcher slice passes 36 focused tests on patched SDK 1.30.0. A transport-boundary regression now refuses unregistered/path-traversal tool names before any authenticated HTTP call (26 related tests pass). Owned job detail reading is extracted to an application service and reused by REST/MCP; 24 existing read/API checks and 5 shared-service/SQL contract checks pass. Shared job listing now has REST/assistant parity and scoped cross-transport pagination tests. Profile references are now SQL-paginated without selecting free text/contact data. Operation dispatch/outbox and hosted OIDC/HTTP and workflow checkpoints remain open. PostgreSQL is available locally; the earlier database blocker is resolved.

Plan: [plan.md](plan.md). Checked items describe verified work; unchecked items still require implementation or validation.
Paths marked “new” are proposed. Keep each task to roughly 3–5 files; split it further if implementation reveals a larger change. Existing API and internal assistant behavior must remain covered during extraction.

## 1. Verify the protocol baseline

- [x] Decide `mcp==1.30.0` vs `v2.x` (decided: stay on patched 1.30.0; see docs/mcp/contracts.md) (latest `v2.3.0`): compare server/auth APIs, supported protocol revisions, and migration notes; record the decision.
- [x] Study official v1.30.0 authentication, stateless HTTP and pagination examples; record applicable decisions and example limitations in docs/mcp/contracts.md.
- [x] Record Python MCP 1.30.0 and independent TypeScript SDK 1.32.2 clients. Real stdio tests negotiate four supported Python revisions and TypeScript 2025-11-25; hosted/assistant-product compatibility remains unverified.
- [x] Define tool annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) in the catalog conventions.
- [x] Define public catalog conventions, output envelope, errors, scopes, and the local launch contract.
- [x] Verify an SDK-only fixture (verified through the real launcher in tests/integration/test_mcp_stdio.py) initializes and lists/calls one harmless tool over stdio; record any dependency upgrade needed.

Dependencies: none. Scope: small.
Likely files: new `docs/mcp/contracts.md`, new `tests/integration/mcp/test_protocol.py`, `backend/pyproject.toml` and lockfile only if required.
Verification: SDK fixture round trip; no production data or external providers.

## 2. Extract one shared read operation

- [x] Move candidate-scoped job detail reading behind an application service with injected ports and explicit DTOs; REST/MCP SQL parity and cross-candidate denial pass.
- [x] Add an authenticated internal capability facade for the local launcher; allow only registered operations.
- [x] Reuse the shared owned job listing from REST, the internal assistant and MCP; adapters present their own output without calling route functions for reads. Real SQL parity, cross-transport pagination and changed-filter cursor refusal pass.

Dependencies: 1. Scope: medium.
Likely files: new application capability service, `routers/assistant_tools.py`, new API facade router, composition wiring, focused tests.
Verification: API/assistant read parity, missing-job behavior, cross-candidate denial, architecture contracts.

## 3. Make shared dispatch suitable for external callers

- [x] Filter tool discovery by authenticated scopes and validate authority again on every call.
- [x] Add safe stable error codes and output contracts while preserving existing receipt consumers.
- [x] Classify reads, network/cost-bearing writes (external catalog is read-only; legacy registry unchanged), gated browser actions, and administrative operations accurately.

Dependencies: 2. Scope: medium.
Likely files: capability registry/models, assistant catalog, new contract DTOs, registry tests.
Verification: revoked-scope race, malformed input, denied direct call to a hidden tool, sensitive-exception redaction.

## 4. Ship the local stdio read slice

- [x] Implement an SDK server and launcher using authenticated calls to the shared API facade.
- [x] Expose `get_capabilities`, `list_jobs`, and `get_job`; keep logs off stdout and credentials out of tool arguments.
- [x] Add disabled-by-default inbound server configuration and a reproducible local launch example.

Dependencies: 3. Scope: medium.
Likely files: new MCP entry point/server/API client, settings, stdio integration tests.
Verification: real subprocess initialize/list/call, clean stdout, backend unavailable, account isolation, process exit.

### Checkpoint A: Local integration

- [ ] A selected real assistant can inspect owned jobs through stdio.
- [ ] Existing API/assistant tests and architecture checks pass.

## 5. Complete bounded read access

- [ ] Complete minimal profile/preferences reads through shared services. Application list/detail reads now share owned services with REST/internal assistant; PostgreSQL verifies pagination parity, foreign/missing denial and private submission/error exclusion.
- [ ] Implement validated cursors, list limits, output limits, and absolute review URLs.
- [ ] Ensure profile output excludes raw CV/contact data by default and each tool requires its own scope.

Dependencies: 4. Scope: medium; split profile and application slices if needed.
Likely files: shared read services, tool catalog, MCP result adapter, read contract tests, API facade wiring.
Verification: pagination stability, oversized results, absent profile, ownership checks, review URL configuration.

## 6. Persist operation identity and replay protection

- [ ] Map existing run records to the operation contract; add only missing durable operation/idempotency storage.
- [x] Atomically enforce principal/tool/key/input-hash identity in PostgreSQL with a unique key table, row-locked renewal and revision compare-and-set. Twenty concurrent identical starts create one operation; changed input conflicts; a recreated service retains identity. Confirmed terminal keys renew after retention while old results remain readable. Active/uncertain work never expires into replay.
- [x] Define retention and uncertain-outcome recovery behavior. (24h retention window and `uncertain` state defined in application/capabilities/operations.py; recovery/reconciliation not implemented)

Dependencies: 3. Scope: medium.
Likely files: operation model/port, database model, repository, migration, integration tests.
Verification: PostgreSQL concurrent identical requests return one operation; conflicting payload returns conflict; restart retains identity.

## 7. Make operation delivery recoverable

- [ ] Implement transactional outbox or equivalent recoverable queue dispatch with existing worker infrastructure.
- [ ] Store checkpoints and terminal results so delivery retries cannot repeat completed effects.
- [ ] Make queued work recoverable after a process crash without reporting false success.

Dependencies: 6. Scope: medium.
Likely files: operation orchestration, enqueue/outbox adapter, worker task, persistence mapping, fault-injection tests.
Verification: crash before/after commit and enqueue, duplicate delivery, provider failure, worker restart.

## 8. Expose operation status and cancellation

- [ ] Add owned `get_operation` and `cancel_operation` tools with explicit cancellation-requested versus stopped behavior.
- [ ] Map domain states to operation states and return safe handoff details.
- [ ] Keep accepted background work independent of transport disconnects.

Dependencies: 5, 7. Scope: medium.
Likely files: operation service, tool catalog, internal facade, worker cancellation integration, operation tests.
Verification: disconnect/reconnect polling, cancellation races, cross-account operation IDs, completed-effect preservation.

## 9. Deliver discovery as an agent workflow

- [ ] Expose durable `search_jobs` and `verify_job` through existing discovery/verification use cases.
- [ ] Enforce saved exclusions, explicit criteria, source authorization, rate limits, and budgets.
- [ ] Return evidence and honest unavailable/partial/uncertain states.
- [ ] Flag `already_seen`/`already_applied` on results from existing records; keep LinkedIn as manual handoff (no session-cookie scraping).
- [ ] Add hostile job-description fixtures (prompt injection) and verify untrusted text is delimited and size-capped.

Dependencies: 8. Scope: medium.
Likely files: shared discovery adapter, assistant tool adapter, catalog, facade wiring, discovery integration tests.
Verification: deterministic source fixtures, no configured provider, provider timeout, duplicate starts, source disconnect mid-run.

## 10. Expose campaign management

- [ ] Extract reusable create/list/inspect campaign handlers with read/write scope separation.
- [ ] Preserve saved criteria snapshots and revision checks.
- [ ] Reuse shared handlers from the internal assistant and MCP.

Dependencies: 9. Scope: medium.
Likely files: shared campaign service, campaign router, assistant adapter, catalog, campaign tests.
Verification: create replay, candidate isolation, paused campaign, concurrent revision changes.

### Checkpoint B: Durable discovery

- [ ] An external client starts a search, disconnects, reconnects, and inspects the same operation/results.
- [ ] Restart and retry tests show no duplicate accepted work; existing discovery UI still works.

## 11. Deliver resume assistance

- [ ] Expose scoped `rate_resume` and `tailor_resume` as durable operations using owned resume/job identifiers.
- [ ] Preserve evidence validation and versioned artifacts; never overwrite the original implicitly.
- [ ] Return an owned artifact reference or UI URL with explicit retention/access behavior.

Dependencies: 9. Scope: medium.
Likely files: resume capability service, catalog, facade wiring, artifact authorization, resume workflow tests.
Verification: fake LLM/provider, unsupported claims, another candidate's resume, repeated key, expired artifact access.

## 12. Deliver application preparation

- [ ] Expose `prepare_application` and `get_application_review` through the existing prepare-only use case.
- [ ] Return a current review link and grounded answer/document references.
- [ ] Keep approval and submission absent from the external catalog and reject attempts to invoke them.

Dependencies: 11. Scope: medium.
Likely files: application capability service, assistant adapter, catalog, facade wiring, preparation tests.
Verification: find-to-review client journey; fresh exclusions, evidence failure, replay, unavailable listing, submission refusal.

### Checkpoint C: Preparation release

- [ ] A tool-only MCP client searches, inspects, tailors, and prepares a reviewable application.
- [ ] Human review/submission and existing web workflows remain intact.

## 13. Implement hosted identity and grants

- [ ] Select an established OAuth provider/library and implement protected resource/authorization discovery for the supported revision.
- [ ] Map validated resource-bound tokens to candidate/client grants with scope, expiry, revocation, and explicit account linking.
- [ ] Keep browser sessions, local shared tokens, and provider credentials separate from remote OAuth credentials.

Dependencies: 3; required before hosted exposure. Scope: medium; split provider provisioning from application integration if needed.
Likely files: new MCP auth adapter, identity/grant service, settings/composition, auth tests, deployment configuration.
Verification: wrong issuer/audience, expired/revoked token, insufficient scope, account-link mismatch, no token passthrough.

## 14. Ship authenticated Streamable HTTP

- [ ] Mount SDK HTTP MCP in the existing API lifespan with feature controls and shared service composition; evaluate stateless HTTP mode.
- [ ] Apply transport security, per-principal limits, correct auth challenges, and graceful shutdown.
- [ ] Expose the same authorized catalog and result semantics as stdio.

Dependencies: 12, 13. Scope: medium.
Likely files: MCP HTTP adapter, API lifespan, settings, scope composition, HTTP integration tests.
Verification: SDK HTTP round trip, malformed Origin/host, missing credentials, parallel principals, disconnect, route disablement.

### Checkpoint D: Hosted compatibility

- [ ] Two independent client implementations complete the supported flow; at least one exercises hosted OAuth discovery.
- [ ] Publish versions and limitations. Do not claim universal assistant support.

## 15. Add optional managed browser assistance

- [ ] Route fill/pause/resume through the existing browser owner with exclusivity, scoped authority, and stop checks.
- [ ] Surface login/MFA/CAPTCHA/missing-answer pauses with owned UI links; preserve existing manual handoffs.
- [ ] Detect lost sessions after restart and require recovery instead of pretending a browser resumed.

Dependencies: 12, 14. Scope: medium; split fill from pause/resume if needed.
Likely files: browser capability adapter, application operation mapping, catalog, run-owner integration, fake ATS tests.
Verification: fake ATS fill-to-review, concurrent browser calls, lost owner, stop request, no autonomous submission.

## 16. Add release observability and rollback controls

- [ ] Record safe mutation audit receipts and bounded outcome/latency/queue metrics.
- [ ] Implement independent read/discovery/preparation/browser switches and document accepted-work drain behavior.
- [ ] Exercise grant revocation, MCP disablement, and continued web access during rollback.

Dependencies: 14; extend for 15 when browser ships. Scope: medium.
Likely files: telemetry adapter, settings, MCP dispatch integration, rollback tests, operations runbook.
Verification: secret/PII redaction, bounded metric labels, disabled transport, accepted work reconciliation.

## 17. Publish integrations and CI coverage

- [ ] Document tested local command and hosted URL/OAuth setup for selected assistants, with secrets outside committed examples.
- [ ] Publish the compatibility matrix, tool reference, scopes, lifecycle, privacy behavior, version policy, and troubleshooting.
- [ ] Add focused offline MCP CI checks and a real-client smoke checklist; keep optional resources/prompts and non-MCP bridges deferred.

Dependencies: 16; include 15 only if browser is advertised. Scope: medium.
Likely files: `docs/mcp/integrations.md`, MCP protocol tests, Makefile, CI workflow, README.
Verification: clean-environment documented setup, two client smoke runs, focused integration tests, `make lint`, `make typecheck`, `make contracts`.

### Checkpoint E: Release readiness

- [ ] Supported clients, transports, authentication, and protocol revisions are explicitly recorded.
- [ ] Baseline works without resources, prompts, sampling, elicitation, or protocol task extensions.
- [ ] Cross-account, replay, crash-recovery, evidence, and review-boundary checks pass.
- [ ] Deployment and rollback instructions match observed behavior; runtime changes are reviewed before release.
