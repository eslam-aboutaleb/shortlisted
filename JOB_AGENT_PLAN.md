# Codex handoff: finish the job-hunting agent

Date: 2026-10-17
Repository: https://github.com/eslam-aboutaleb/job-hunting-assistant
Baseline fixes: PR #5, branch `fix/real-agent-execution-and-isolation`, original commit `05d2102828322ea8145966b884ca2339ea303dc7`, with CI repairs through `881a8f8`.
Status: implementation plan; unchecked items are not completed features.

## Instructions for VS Code Codex

Implement this plan in dependency order, starting with Phase 0. Inspect the current checkout, AGENTS.md, existing tests, and earlier planning issues #1–#4 before editing. PR #5 may have advanced or merged: reconcile its final changes instead of overwriting newer work. Reuse existing application use cases, submission gates, repositories, queues, and browser checkpoints. Do not create a second agent, application ledger, or policy engine alongside them.

Work in small reviewable commits. For each phase, update this file with files changed, checks run, results, limitations, and remaining tasks. Mark a checkbox complete only when its acceptance criteria pass. Mocked frontend tests do not prove real browser or provider behavior. Do not replace missing execution with simulated counts, green health badges, or optimistic success.

User intent is an assistant that can search and apply through tools/MCP/browser automation, maintain context, explain progress, recover from interruptions, and provide a coherent chat experience. A broad instruction to apply can authorize a bounded campaign; do not ask again for every routine reversible step. Capture that authority as a versioned policy. Never invent qualifications, work history, eligibility, or answers absent from verified candidate information. When a required fact is unknown, request the missing fact and resume afterward.

## Current implementation and limitations

PR #5 introduced:
- A bounded model/tool/observation loop and real receipts in `backend/app/application/assistant/runtime.py`.
- Candidate-scoped tool adapters in `backend/app/interfaces/api/routers/assistant_tools.py`.
- Persisted chat through `routers/assistant.py` and frontend `SearchCopilotPage.tsx`.
- Review-only preparation batches through Celery in `workers/batch.py`, with actual application IDs, checkpoints, and pause/cancel state checks.
- Candidate-scoped connection state, actual diagnostic probes, and migration `0018_connection_ownership`.
- Browser leases bound to owned live runs, real pause/resume, and exclusive browser-action guards.
- Correct SQL assistant message roles and persisted receipt status/timestamps.

Still limited:
- Chat is synchronous and bounded, with no durable conversational task orchestration or live event stream.
- Native search refreshes details and screens known constraints, but personal fit and full eligibility/application availability remain unverified.
- Automatic batch submission is explicitly unsupported. Preparation is not submission.
- Connection settings do not provide secure provider credential onboarding; unsupported credential payloads are rejected.
- Browser control is tied to a live process-local run; cross-worker routing/recovery needs implementation.
- WebMCP, voice, and the full UI redesign remain incomplete.
- Local verification reported 181 backend tests and 11 frontend tests passing, plus targeted typing/lint. PostgreSQL-backed application integration tests were blocked by no database. These numbers describe that run, not a guarantee for the current checkout.

## Delivery status — 2026-10-18

The roadmap remains incomplete. This checkout reconciles PR #5 (`05d2102` plus its CI repairs) with the
workspace/MCP work that was already uncommitted when this session began. No issue
is closed by the changes below.

PR #5 now carries the baseline repairs independently in `9f9f494`, `b20bc19`, and `881a8f8`:
metadata-aware migration 0018, bounded retries of actual browser screenshots,
an adequately sized Xvfb display, isolated test database configuration, and
SQL worker-race/ownership and assistant execution regression tests. Its coverage
gate remains 87%. The fresh baseline CI run is
[39112668063](https://github.com/eslam-aboutaleb/job-hunting-assistant/actions/runs/39112668063).
Before publishing, PR #5 passed 19 targeted SQL/migration/capture tests, 8 runtime
tests, strict typing of 326 source files, all pre-commit checks, and all 602
frontend tests plus types/lint/build. Integrating those repairs here preserves
the fuller roadmap CI and SQL tests; all 15 combined runtime boundary tests pass.
The additional 21 adapter/SQL regressions pass on the baseline, covering real
preparation replay, memory ownership, provider failures and secret redaction,
actual browser/PDF diagnostics, and disconnect racing a successful probe.
All 22 combined adapter/SQL cases pass on the roadmap branch as well.
The PR descriptions track the subsequent full-suite and GitHub CI results.

| GitHub issue | Verified slice in this change | Outstanding work |
| --- | --- | --- |
| [#1 Core runtime](https://github.com/eslam-aboutaleb/job-hunting-assistant/issues/1) | Real SQL claim/recovery tests; persisted campaign snapshots; serialized policy versions/revocation; bounded searches/detail refresh; typed search dimensions; atomic exact-key ingestion and retained candidate decisions; attributed geographic evidence; explainable query ordering with exclusion/salary checks | Personal fit and complete eligibility, campaign submission grants/expiry, durable conversational runs/events, automated submissions, schedules |
| [#2 Agent experience](https://github.com/eslam-aboutaleb/job-hunting-assistant/issues/2) | Candidate-scoped SQL/HTTP history and connection checks; receipts saved before the next provider call; real-browser takeover/handback and replay regression | Full domain capability coverage, secure provider onboarding, cross-worker browser recovery, follow-through integrations |
| [#3 Workspace](https://github.com/eslam-aboutaleb/job-hunting-assistant/issues/3) | Opt-in `/workspace` uses real messages/receipts, saved settings, campaign save/search/pause/cancel controls, result cards, actual detail requests and listing evidence refresh, visible control errors, draft/refresh recovery; desktop/phone browser acceptance | Campaign policy editing, persisted event streaming, runtime-owned interventions, complete review journey and voice |
| [#4 MCP/WebMCP](https://github.com/eslam-aboutaleb/job-hunting-assistant/issues/4) | Shared schema-validated native dispatcher; pinned official MCP SDK; guarded HTTP transport and contract tests; read-only experimental WebMCP publisher | Production MCP connection wiring/credential ownership, browser-native publisher validation, actual employer tool discovery/execution, shared-session Playwright MCP |

The application currently supports review-only preparation through this runtime.
The MCP adapters are foundations with deterministic contract tests, not configured
live integrations. Playwright MCP remains unavailable until shared browser
ownership can be verified. The WebMCP publisher follows the upstream experimental
`document.modelContext.registerTool(..., { signal })` lifecycle; mocks do not prove
browser-native support. The employer bridge is metadata validation only.

### Reproduce the fixture stack

```sh
docker compose -f docker-compose.acceptance.yml up --build
# Open http://127.0.0.1:15173/workspace
# In another terminal, verify API + frontend + queued worker execution:
python3 scripts/acceptance_smoke.py
```

This separate stack uses synthetic listings, a scripted model provider, real
PostgreSQL/Redis, the API, applications worker, frontend and local employer pages.
It does not read provider credentials from the developer's environment. The
scripted fixture intentionally performs a fixed search/preparation journey;
its output is not evidence of a live model's planning quality or employer support.

The default `docker-compose.yml` remains the normal development stack. Chromium
is included by the acceptance stack's existing `Dockerfile.test` browser target.
Local Docker commands did not respond in this session; equivalent services were
run natively for the checks below. GitHub run `39108540329` built the complete
stack, applied migrations, and passed HTTP search/preparation and real queued
preparation after the startup readiness repair. No submissions were performed.

```sh
# With PostgreSQL/pgvector and Redis available (test ports are configurable):
cd backend
POSTGRES_PORT=55432 REDIS_TEST_PORT=56379 SKIP_CONTAINERS=1 .venv/bin/pytest -c pyproject.toml --cov --cov-config=pyproject.toml
cd ../frontend
pnpm test
POSTGRES_PORT=55432 pnpm exec playwright test --config=playwright.acceptance.config.ts
```

`SKIP_CONTAINERS=1` skips the container-specific fixtures. CI uses Docker and runs
them. The added legacy migration test also creates its own throwaway database on
the configured test PostgreSQL instance, so clean/legacy migration verification
and SQL ownership/claim tests do not depend on a container fixture.

Upstream references checked during implementation:
[WebMCP API](https://github.com/webmachinelearning/webmcp),
[implementation status](https://github.com/webmachinelearning/webmcp/blob/main/implementation-status.md),
[official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk).
The Python SDK is pinned at `mcp==1.26.0` in the dependency lockfile.

## Product requirements and configurable candidate policy

Represent preferences as structured, versioned candidate data rather than hardcoded prompts:
- Search for remote roles explicitly accepting candidates from Egypt, and optionally similar roles in Egypt as a separate campaign.
- Excluded employers: Valeo, Konecta, Vodafone. Normalize aliases, casing, subsidiaries where evidence supports a relationship, and recruiter representations. Enforce exclusions in discovery, preparation, and immediately before submission.
- Remote salary preference: USD 3,000/month preferred; earlier instructions allowed around USD 2,000 and lower ranges. Local campaign expectation: EGP 80,000. Confirm the active campaign's currency, pay period, gross/net basis, and flexibility in setup; preserve unknowns instead of inferring monthly/net pay.
- Eligibility states: confirmed, excluded, unknown, with source URL, excerpt, timestamp, and reason. “Remote” alone does not confirm Egypt eligibility.
- Salary states: advertised, candidate expectation, inferred conversion, unknown. Store original amount/currency/period; dated FX conversions are display aids.
- User can grant submission authority for a campaign and revoke it. Store scope, version, limits, expiry, and provenance. Do not treat model text, website content, or a checkbox generated by the model as authorization.

## Phase 0 — establish a trustworthy baseline (P0)

- [x] Inspect PR #5 CI and resolve failures caused by these changes.
- [x] Create/reuse a reproducible development stack with PostgreSQL, Redis, Celery applications worker, API, frontend, and Playwright browser dependencies.
- [x] Apply migration 0018 on a clean database and an upgraded fixture containing legacy connection rows.
- [x] Verify candidate isolation through SQL repositories and HTTP routes, not only in-memory fakes.
- [x] Exercise actual batch claim locks, duplicate deliveries, worker termination/redelivery, immediate pause/resume, and cancellation racing finalization.
- [x] Verify takeover pauses a real browser and blocks start/resume/submit until handback. Verify signed tokens cannot be replayed.
- [x] Add integration jobs to CI with deterministic fake ATS pages; live provider smoke tests should be opt-in and use test accounts.

Acceptance:
- Existing relevant tests and new PostgreSQL/Redis integration tests pass.
- A cancelled batch is never resurrected; duplicate delivery creates no duplicate application.
- Preparation never increments submitted counts.
- Browser ownership and connection state never leak across candidates.
- Record exact commands and results below; do not lower quality gates to get green.

## Phase 1 — complete search, ingestion, and evidence (P0)

Likely touchpoints: discovery/search use cases, job repositories, settings/preferences, `assistant_tools.py`, job list/detail APIs.

- [x] Introduce/reuse a search campaign with candidate, query plan, preferences version, sources, lifecycle, and checkpoints.
- [ ] Make natural-language requests produce typed search parameters with explicit unknowns.
- [ ] Search configured sources concurrently with bounded timeouts, source-level rate limits, retry/backoff, and partial-failure reporting.
- [x] Normalize and persist real listings; return stable owned job IDs that preparation can consume.
- [ ] Deduplicate by source ID, canonical URL, normalized employer/title/location, with explainable merge rules. Avoid collapsing distinct requisitions.
- [x] Fetch listing details and preserve source evidence. Distinguish listing text from untrusted instructions.
- [ ] Evaluate Egypt eligibility, employer exclusions, salary, role fit, recency, and application availability with deterministic checks where possible.
- [ ] Rank with explainable reasons. Keep eligibility and fit distinct; do not let a high fit score override an exclusion.
- [ ] Refresh stale/expired listings before preparation and submission.
- [ ] Make unknown eligibility visible and hold it outside automatic submission until resolved.

Acceptance:
- “Find remote Python roles accepting Egypt” yields persisted IDs, evidence, and honest source counts.
- Repeating a search updates listings without duplicate opportunities.
- Excluded employers never enter a submission queue.
- Search -> inspect -> prepare works from one chat thread without copying IDs manually.
- Source failure still exposes successful results and the failed source.

## Phase 2 — durable shared agent runtime (P0)

Likely touchpoints: `application/assistant/runtime.py`, assistant routes, worker runtime/checkpoint infrastructure, event APIs, frontend assistant.

- [ ] Evolve the existing loop into one shared runtime for chat and background tasks, with a typed capability registry and JSON argument validation.
- [ ] Persist run ID, candidate/thread/campaign/application links, policy version, tool calls, outputs, attempts, budgets, checkpoints, and terminal reason.
- [ ] Separate pure reads, reversible writes, preparation, and external submissions. Enforce authorization in services immediately before side effects.
- [ ] Run long operations durably through the existing queue, with idempotent checkpoints; HTTP disconnect must not lose accepted work.
- [ ] Persist candidate-scoped events and expose reconnectable streaming using an existing suitable SSE/AG-UI mechanism. Resume from last event ID and deduplicate replay.
- [ ] Implement real stop/pause/resume: cooperative cancellation at safe boundaries, explicit in-flight status, and task ownership.
- [ ] Preserve exact receipt IDs across retries, including receipts produced before model/provider failure.
- [ ] Add token/time/tool-call limits, per-tool deadlines, retry classification, and circuit breakers. Expose blocked/unavailable/partial states.
- [ ] Serialize conflicting thread turns and application/browser actions. Define handling for simultaneous messages and multi-tab clients.
- [ ] Select context from verified profile facts, active preferences, recent messages, and durable receipts. Summarize without promoting inferred text to user authority.
- [ ] Expose real capabilities for searching, saving filters, creating campaigns, preparing applications, inspecting status, and controlling batches. Never advertise an unimplemented tool.
- [ ] Prevent tool output and page prompt injection from granting authority or overriding policy. Redact credentials from logs and model input.

Acceptance:
- A multistep request executes real tools and produces inspectable receipts/events.
- Reload or reconnect restores messages, progress, outstanding questions, and task state.
- A worker restart resumes from a durable checkpoint without repeating completed side effects.
- Model failure retains results; cancellation cannot be reported as completed.
- Cross-candidate resource access fails even when valid resource IDs are supplied.

## Phase 3 — reliable application execution and controlled autonomy (P0)

Likely touchpoints: existing application planner/engine, ATS adapters, submission gates, batch worker, policy evaluation, application ledger.

- [ ] Unify the path: eligible persisted job -> candidate facts/documents -> application plan -> form filling -> validation -> authorized submission -> verified outcome.
- [ ] Support common ATS flows incrementally (start with existing supported adapters and deterministic fixtures, then Greenhouse/Lever/Ashby/Workday where feasible). Publish actual capability coverage.
- [ ] Handle uploads, required questions, multi-step forms, validation errors, changing fields, and session expiry.
- [ ] Resolve screening answers from verified facts with evidence and confidence. Ask once for missing required information; do not invent salary history, work authorization, years of experience, or credentials.
- [ ] Bind approvals/authorization to candidate, application/plan hash, policy version, and relevant document/answer versions. Changes invalidate stale approvals where material.
- [ ] Enforce employer/domain exclusions, eligibility, limits, authority, and revocation immediately before submit.
- [ ] Enable automatic batch submission only after this phase's gates pass. Existing supported review modes must remain functional.
- [ ] Distinguish prepared, filled, awaiting candidate, submitting, confirmed submitted, uncertain, rejected, expired, and failed.
- [ ] Verify submission from actual confirmation UI/receipt/application ID. A click or HTTP 200 alone is insufficient.
- [ ] On crash after clicking submit, enter uncertain state and reconcile before retry. Prevent duplicate submissions across campaigns/workers.
- [ ] Add per-campaign/day/employer limits, retries only for safe operations, and stop conditions.
- [ ] Provide manual browser takeover for login, CAPTCHA, MFA, unusual questions, and recovery, then re-observe and validate on handback.
- [ ] Route browser commands to the owning worker through authenticated session ownership, or recover from durable checkpoints. Do not expose browser credentials/session endpoints to other candidates.

Acceptance:
- Deterministic fake ATS tests cover success, unknown question, validation failure, expiry, takeover, crash-before-submit, and crash-after-submit.
- Uncertain outcomes are never silently retried as a fresh submission.
- Campaign revocation prevents the next external submission.
- An exclusion added while a batch is running blocks subsequent matching applications.
- A preparation receipt is never shown as an application confirmation.

## Phase 4 — secure MCP and provider integrations (P1)

Reference: https://github.com/webmachinelearning/webmcp
Verify current official documentation and implementation status before choosing APIs; do not assume WebMCP is a universal remote MCP/browser-control substitute.

- [ ] Define one adapter interface around the runtime's capability registry: discovery, argument schema, execute, cancel where supported, health, permissions, and receipt.
- [ ] Support configured MCP transports with bounded startup/tool timeouts and negotiated protocol versions. Reuse a maintained SDK.
- [ ] Add an explicit capability inventory showing available, unconfigured, disconnected, unsupported, and degraded states.
- [ ] Implement encrypted server-side secret references, OAuth where supported, scopes, refresh/revocation, rotation, and candidate ownership. Keep secrets out of frontend storage, logs, receipts, and model prompts.
- [ ] Restrict server configuration to authorized actors; defend against arbitrary command execution, SSRF, unsafe destinations, and untrusted tool descriptions.
- [ ] Prototype WebMCP in the managed browser for sites that expose supported tools. Map calls through the same policy gates and receipts.
- [ ] Preserve browser/DOM automation as fallback when no suitable site tool exists; show which adapter actually executed.
- [ ] Evaluate useful adapters by need: web search, browser automation, document parsing/generation, and optional email confirmation reading.
- [ ] Integrate email only with explicit candidate account authorization and minimal scopes. Sending/contacting employers must be within explicit campaign/user authority; do not add outreach implicitly.
- [ ] Add connector contract tests, disconnect tests, secret-redaction tests, and tool-schema drift handling.

Acceptance:
- One configured integration completes a real end-to-end task with a stored receipt.
- Missing/disabled integrations fail honestly and can be replaced without changing orchestration.
- Candidate A cannot use candidate B's credentials or sessions.
- Disconnection prevents new calls; in-flight behavior is documented and visible.
- WebMCP demo proves actual discovered site capability execution, not a mocked compatibility badge.

## Phase 5 — frontend journey and UI redesign (P1)

Likely touchpoints: `SearchCopilotPage.tsx`, conversation state, jobs, automation, applications/browser view, connection settings, shared query/event state.

- [ ] Use a coherent workspace with conversation, ranked results, task progress, and application detail/review context.
- [ ] Replace generic chat-only output with typed cards for search results, eligibility evidence, missing questions, plans, confirmations, and failures.
- [ ] Keep one clear primary action per state: inspect, prepare, answer, approve within scope, take over, resume, or retry safely.
- [ ] Display remote/local campaign, salary currency/period, verified vs unknown eligibility, and active exclusions.
- [ ] Show a live activity timeline backed by persisted events; expose receipts without overwhelming the main conversation.
- [ ] Add real stop/pause/resume controls connected to task state, with “stopping after current safe step” where appropriate.
- [ ] Restore selected thread/campaign, messages, result filters, draft answers, and active tasks after refresh. Treat local cache as a cache, never authoritative evidence.
- [ ] Prevent history fetches from overwriting newly sent messages; handle multi-tab updates and optimistic-message reconciliation.
- [ ] Add understandable connection onboarding with real diagnostic results and actionable errors.
- [ ] Make takeover/handback failures visible in the UI rather than console-only.
- [ ] Remove obsolete AG-UI/mock-flow code once callers migrate, preserving useful existing review components.
- [ ] Provide responsive layouts, keyboard navigation, visible focus, semantic headings, accessible status announcements, reduced motion, and readable contrast.
- [ ] Implement consistent loading, empty, partial-success, offline/reconnecting, unavailable, and error states.
- [ ] Use meaningful RTL/component tests plus browser E2E for the actual journey. Check phone and desktop layouts.

Acceptance:
- A new user can configure a profile/provider, search, understand eligibility, prepare, answer missing facts, and review an outcome without navigating undocumented routes.
- Refresh preserves context; reconnect does not duplicate messages or activity.
- No UI reports a successful action before a real receipt exists.
- Keyboard-only users can complete the review/takeover journey.
- UI copy exposes uncertainty and current authority without technical implementation jargon.

## Phase 6 — scheduling, tracking, and recovery (P1)

- [ ] Persist recurring campaign schedules with timezone, cadence, limits, next run, and last outcome.
- [ ] Scheduled discovery and scheduled submission are separate permissions. Do not infer recurring submission authority from a one-time request.
- [ ] Re-evaluate policy and exclusions on every run and immediately before external actions.
- [ ] Provide application tracking with source links, timestamps, receipts, stage changes, and export.
- [ ] Reconcile outcomes using authorized sources, with provenance and deduplication.
- [ ] Add operational metrics for source failures, tool errors, queue delay, uncertain submissions, and duplicate prevention; exclude private candidate content by default.

Acceptance:
- Pause/revoke stops future scheduled work.
- Timezone and missed-run behavior are tested.
- A schedule or provider failure is visible and recoverable.
- All status changes are attributable to a real observation or explicit user update.

## Phase 7 — voice (P2; after the text workflow is reliable)

- [ ] Add microphone permissions, speech-to-text input, editable transcript, and optional text-to-speech output.
- [ ] Route voice through the same chat/runtime/policy path; voice must not bypass gates.
- [ ] Support interruption and stopping playback independently from cancelling background work.
- [ ] Make recording state, errors, privacy controls, and text fallback accessible.
- [ ] Evaluate English and Egyptian Arabic based on real supported provider capability.

Acceptance:
- Speaking a request performs the same task as text, with the same receipts and authority.
- Misrecognition can be corrected before consequential action.
- Denied microphone access leaves the complete text experience usable.

## Release gates

Do not label the product “full autopilot” until:
- [ ] Real search results become persisted, deduplicated, evidence-backed opportunities.
- [ ] A complete test campaign executes supported application flows and produces verified confirmations.
- [ ] Exclusions and authority checks survive worker restarts and concurrent policy changes.
- [ ] Ambiguous submission outcomes cannot trigger duplicate sends.
- [ ] Chat, queues, browser takeover, and frontend share one durable source of truth.
- [ ] PostgreSQL/Redis/browser integration checks and the core UI E2E suite pass in CI.
- [ ] Unsupported sites/capabilities are shown honestly.
- [ ] Setup/deployment/recovery documentation matches the shipped behavior.

## Suggested delivery order

1. Baseline integration validation and fixes.
2. Search ingestion, eligibility evidence, and exclusions.
3. Durable runtime/events plus chat-driven campaign operations.
4. Supported ATS execution, reconciliation, and bounded submission authority.
5. MCP/provider onboarding and WebMCP proof of concept.
6. Frontend workspace improvements incrementally alongside phases 1–5.
7. Scheduling/tracking and finally voice.

Do not wait for a complete redesign to expose working backend features. Ship each vertical journey with its UI and tests. Do not postpone correctness gates until after automatic submission is enabled.

## Implementation log

### 2026-10-18 — baseline and truthful workspace foundation

- Commits: `5d7fbe3` (backend/contract fixtures), `8166faf` (workspace/acceptance stack),
  on `feat/job-agent-roadmap-foundation`, based on PR #5's `05d2102`.
- Backend changes: candidate-scoped history updates and receipt checkpoints,
  migration 0018 compatibility, shared schema-validated native dispatcher, bounded
  model calls/disconnect checks, persisted discovery IDs, official MCP HTTP SDK
  boundary, conservative WebMCP metadata/evidence handling. Unsupported browser
  MCP execution fails explicitly.
- Frontend changes: actual server history, receipts/results/detail requests,
  visible control/connection errors, unavailable voice, optional workspace route,
  read-only experimental WebMCP publishing and synthetic browser acceptance.
- Initial complete backend gate from `backend`:
  `POSTGRES_PORT=55432 REDIS_TEST_PORT=56379 SKIP_CONTAINERS=1 .venv/bin/pytest -c pyproject.toml --cov --cov-config=pyproject.toml`
  — 4,371 passed, 23 skipped, 180 deselected, 8 expected failures;
  **87.0665% statement+branch coverage**, satisfying the unchanged 87% gate.
- After the final disconnect guard, the focused runtime/SQL/browser run passed
  30 tests. The full frontend run passed 622 tests. Backend Ruff, formatting,
  mypy (334 files), all three import contracts, frontend lint/types/build passed;
  initial bundle 117.3 KB gzip against the existing 200 KB budget.
- Real Redis worker termination/redelivery and real Chromium takeover/token
  replay are included in the backend checks. Provider contract tests use fixtures;
  they do not establish live provider or browser-native WebMCP compatibility.
- Docker daemon remained unresponsive (including a bounded recheck). Compose
  configuration validates; actual image build/start is still unverified.

### 2026-10-18 — persisted search campaigns and policy version history

- Commit: `3568c6d` on `feat/job-agent-roadmap-foundation`.
- Campaign domain/repositories, migration 0019, `/campaigns` routes, native
  create/list/inspect/search tools, and workspace controls now use a persisted
  search preference snapshot, a configuration hash, selected sources, an
  informational policy reference, lifecycle revision, and the existing completed
  search-run key. There is no second application ledger or submission grant.
- Campaign searches use the existing discovery pipeline. Pause/cancel prevents
  the next campaign search; in-flight reads can finish. Atomic revision checks
  prevent stale writes and resurrection of a cancelled campaign.
- Source I/O overlaps with bounded concurrency, per-attempt deadlines, sequential
  paced queries per source, existing bounded retry/backoff, sanitized unknown
  errors, and partial failure receipts. Persistence/event publication stays
  sequential because subscribers can share a SQL transaction. Rate pacing is
  per discovery run; global quotas across workers remain outstanding.
- Policy replacement now locks the candidate's policy history, advances versions
  after revocation, supersedes the preceding active version, and ensures active
  lookups/scheduling never fall back to older legacy grants.
- Focused discovery/policy tests: 120 passed. Real SQL campaign/policy plus
  assistant regression tests: 21 passed. Additional native campaign/lifecycle
  contract tests: 6 passed. Workspace Chromium acceptance: 2 passed (real HTTP/SQL,
  synthetic source and scripted provider); frontend: 622 passed. Backend mypy:
  339 source files; frontend build: 117.4 KB initial gzip, 50 chunks.
- Final complete backend command (from `backend`):
  `POSTGRES_PORT=55432 REDIS_TEST_PORT=56379 SKIP_CONTAINERS=1 .venv/bin/pytest -c pyproject.toml --cov --cov-config=pyproject.toml`
  — **4,378 passed**, 23 skipped, 180 deselected, 8 expected failures in 335.30s;
  **87.4288% statement+branch coverage**, above the unchanged 87% gate.
  The six additional campaign contract tests were added after this run started
  and pass separately. All repository-wide pre-commit hooks also pass.
- Browser command (from `frontend`):
  `POSTGRES_PORT=55432 pnpm exec playwright test --config=playwright.acceptance.config.ts`
  — 2 passed in 10.2s. `pnpm test` — 622 passed. `pnpm lint`, `pnpm build`,
  backend Ruff/formatting, `.venv/bin/mypy`, and `.venv/bin/lint-imports` all pass.
- Remaining: durable accepted chat tasks/events, authority with grant expiry and
  service-side revocation checks immediately before submission, verified
  eligibility/salary/evidence, secure provider onboarding and production MCP
  wiring, browser worker ownership/recovery, complete review UI, schedules and
  real voice. The search campaign checkpoint does not resume an interrupted
  conversational task or authorize unattended applications.

### 2026-10-18 — fixture worker executes real queued plans

- Review: [draft PR #6](https://github.com/eslam-aboutaleb/job-hunting-assistant/pull/6),
  stacked on PR #5. All four planning issues remain open.
- Added an optional injected LLM to the existing worker composition root and an
  explicit test-only acceptance worker. Both the acceptance API and worker now
  use the synthetic provider; the worker reuses the production batch task and
  planner. The fixture configuration clears provider credentials.
- The real Redis/SQL acceptance test starts a Celery worker, delivers a production
  preparation batch, and checks two actual owned application plans and zero
  submissions. It does not replace task execution with eager mode or simulated
  application IDs.
- Focused queue/worker/campaign command from `backend`:
  `POSTGRES_PORT=55432 REDIS_TEST_PORT=56379 SKIP_CONTAINERS=1 .venv/bin/pytest -c pyproject.toml ../tests/integration/test_agent_queue_recovery.py ../tests/unit/workers ../tests/unit/interfaces/test_campaign_router.py --cov --cov-append --cov-config=pyproject.toml`
  — 103 passed in 29.39s; combined coverage **87.56%**. This extends the prior full
  run; it is not a second full-suite run or 103 additional unique tests.
- Backend Ruff/formatting and mypy still pass. The updated acceptance compose
  configuration validates; its container build/start remains unverified locally.
- `scripts/acceptance_smoke.py` checks a fixture-only identity endpoint before
  mutations, then exercises the frontend shell, real chat search/preparation,
  production queued batch task, and stored plan/zero submitted counts. The same
  smoke passed locally with native PostgreSQL/Redis and the acceptance API,
  frontend, worker and synthetic ATS; temporary child processes were cleaned up.
- CI's independent acceptance job builds/starts the actual isolated acceptance compose
  stack and runs that smoke, with failure logs and cleanup. This container check
  is pending GitHub execution; native smoke success does not certify the image.

### 2026-10-18 — CI environment repair

- GitHub run `39080069854` passed frontend validation but failed backend setup:
  the session environment fixture removed CI's LLM roles before module-scoped
  migration subprocesses ran. The developer `.env` masked this locally. The
  session fixture now installs a complete synthetic environment and preserves
  explicit test database URLs; function-level negative configuration tests still
  start without those settings.
- The same CI run hit a Chromium screenshot error after headed takeover.
  CI and the browser test image now provide a 1920x1080 X display for the
  1440x900 browser viewport. Remote verification of that display change is pending.
- Focused SQL migration/UoW/policy, configuration and real-browser regressions:
  51 passed in 27.18s. No checks were skipped or thresholds lowered.


### 2026-10-18 — listing evidence and current submission exclusions

- Source configuration, compliance checks, paced queries and bounded retries now
  share a per-source budget. Partial results survive a later query timeout;
  receipts count sources actually queried and distinguish unavailable sources.
  A completion/claim race found in the full integration suite now preserves a
  completed search claim; failed uncommitted runs remain retryable.
- New owned listing refresh uses the existing source adapter and job repository.
  Identity changes are refused; only source 404/410 proves closure. Source URL,
  timestamp, description hash/excerpt, advertised salary and geographic evidence
  are persisted. Reserved verification metadata supplied by a source is stripped.
  The refresh writes only listing detail columns, preserving a concurrent shortlist
  decision. Repeated sequential discovery retains the stable job ID and decision.
- Campaigns can save an optional eligibility country (migration 0020), separate
  from location filters. Native `verify_job` and the workspace detail drawer expose
  actual refresh results. Explicit supported English Egypt hiring statements can
  establish geographic hiring evidence; remote/worldwide alone cannot. Other
  countries and personal work authorization remain unknown. Listing text never
  creates an approval, a personal fact, or a submission grant.
- Preparation checks saved employer/domain exclusions before source I/O and again
  after refresh. Submission services require a policy callback and recheck current
  owned exclusions immediately before the adapter click. SQL reads refresh cached
  settings/policies. Bound batch policies must still be the latest active version.
  New application plans retain the listing description hash; a later refresh
  invalidates reuse of an older plan at submission. Existing manually constructed
  legacy plans have no hash; full persisted approval/document/answer binding is
  still a separate Phase 3 requirement.
- Real PostgreSQL/HTTP tests verify ownership before source fetch, reject forged
  refresh fields, preserve concurrent shortlist changes, and observe an exclusion
  written by another transaction. Service tests prove changed policy and stale
  description plans cause zero submit clicks. Focused planning/submission/API
  regressions: 162 passed; discovery/claim regressions: 66 passed. Backend mypy
  (344 files), Ruff and all three import contracts pass.
- Workspace acceptance: 2 passed in 8.2s (Chromium, actual HTTP/SQL, scripted model
  and synthetic listings). The fixture uses its own candidate so its prepared
  applications cannot pollute the normal shell suite's empty candidate.
- GitHub run `39081162796` passed backend lint/types/migrations/unit/integration/
  browser tests and frontend checks, and passed the workspace acceptance journey.
  The legacy frontend browser suite failed an empty-applications assumption after
  the earlier fixture shared its candidate, and intermittently treated the
  documented no-profile 404 as a script error. Candidate isolation and a narrowly
  attributed expected-404 assertion fix those failures. Both browser regressions
  passed on a fresh throwaway PostgreSQL database and unused API ports.
- Limitations: geographic evidence is deliberately narrow and separate from fit,
  personal authorization and full eligibility. Changed listing text is flagged;
  automatic re-ranking is not implemented. Global source quotas and atomic
  discovery/decision conflict handling remain outstanding. Automatic submission,
  durable conversational tasks/events, grants/expiry, secure provider onboarding,
  cross-worker browser routing, schedules and voice are not completed here.
- The complete backend run passed 4,415 tests with 23 skipped, 180 deselected,
  and 8 expected failures, but exposed one worker composition failure: a
  persistence `JobRecord` was passed to the domain engine. The worker now converts
  it to `Job` and explicitly checks the application candidate. The triage test's
  old planner workaround was removed; it now exercises the actual planner with a
  synthetic model. Worker/triage/SQL-cache/real-queue regressions then passed
  106 tests in 29.90s; combined statement+branch coverage is **87.52%**. This is a
  full run plus a focused repair check, not a claimed clean full-suite result.
- `pnpm test`: 622 passed; lint, types and production build pass, with 117.4 KB
  initial gzip and 50 chunks. The complete existing frontend browser suite passed
  125 tests, with its 9 existing skips, in 4.2m on an isolated native database.
  It used the CI command's `--update-snapshots`; regenerated snapshots are not
  evidence of comparison with historical pixel baselines.
- The actual acceptance image build/start remains pending CI; native browser
  success does not verify the container. The next GitHub run must validate the
  complete repaired backend suite and actual container smoke.


### 2026-10-18 — clean coverage and browser capture recovery

- A clean complete backend rerun on `030c1f3` passed **4,416 tests**, with 23
  skipped, 180 deselected and 8 expected failures in 303.62s. Statement+branch
  coverage was **87.50%**, above the unchanged 87% threshold. This supersedes the
  earlier full-run failure followed by a focused worker repair check.
- GitHub run `39083247969` passed frontend checks and 4,434 backend tests,
  including container-dependent SQL checks, but failed one real-browser handback
  capture with Chromium's `Page.captureScreenshot: Unable to capture screenshot`.
  Its coverage gate passed at 87.61%. The virtual display change alone did not
  eliminate this intermittent failure.
- `infrastructure/browser/capture.py` now activates the current tab and retries
  only that specific compositor refusal, at most three captures. Other errors
  and persistent refusals propagate. Production sessions and the synthetic ATS
  browser session share this capture function; no image or evidence is fabricated.
  The official [Playwright headful background-tab issue](https://github.com/microsoft/playwright/issues/16307)
  documents a related rendering condition; it does not establish this failure's
  exact cause.
- Focused capture/manager/session and actual Chromium application/takeover
  regressions: **86 passed in 31.07s**. Backend Ruff/formatting, mypy (345 files),
  and all three import contracts pass. Linux CI validation is pending.
- The complete acceptance image build/smoke now runs in its own CI job, independent
  of the backend/browser jobs, with a 20-minute timeout, failure logs and cleanup.
  An unrelated test failure can no longer skip this deployment validation.
- Approval review briefly prevented new real-browser execution because its usage
  limit had been reached. After the reset time and the candidate's continuation,
  review became available and the 86-test real-browser check above completed.

### 2026-10-18 — acceptance startup readiness

- GitHub run `39107778964` built the complete acceptance images and applied all
  migrations, then exposed a startup race: the published API port closed its
  first health connection before Uvicorn was ready. This was an API readiness
  failure, before any search or queue action ran.
- `scripts/acceptance_smoke.py` now waits for both API and frontend read-only
  probes, accepting transient HTTP disconnects within a 180-second deadline and
  using at most five seconds per probe. Mutating requests are never retried.
- Three regression tests reproduce the initial disconnect, deadline exhaustion,
  and the prohibition on replaying a mutating request; all pass. Ruff and format
  checks pass. Full container smoke execution still requires the repaired CI run.

### 2026-10-18 — typed search and persisted screening follow-through

- Native `search_jobs` accepts schema-validated role, location, technology, work
  arrangement and geographic hiring country fields. Requested unknowns are
  explicit in the receipt. Egypt hiring criteria do not become an Egypt office
  filter. Existing campaigns retain their immutable snapshots; changing criteria
  requires a new campaign. The campaign API/UI now saves work arrangements.
- `search_intent.py`, the existing `JobRanker` and `search_review.py` reuse the
  existing discovery pipeline, hard filters, salary policy and exclusion gate.
  Results are ordered by literal query terms and recency, with reasons; this
  neither fabricates a personal fit score nor changes `job_matches` scores.
- `listing_evidence.py` overlaps up to three provider detail fetches within each
  existing per-listing deadline, then serializes SQL writes. After I/O,
  `search_results.py` rereads current settings and the active policy. Known
  employer/domain, geography, listing identity/liveness, salary and saved filter
  vetoes appear as separately inspectable excluded results. Unknown geography,
  salary/FX, personal authorization, availability and fit remain explicit.
- Owned job metadata retains the actual checks, query reasons, content and
  preferences hashes, settings version, policy ID/version and check timestamp.
  Source payloads cannot forge either reserved evidence namespace. A refresh
  clears old screening metadata. Detail writes preserve candidate decisions.
- Preparation and the existing submission callback preserve the requested country
  during refresh and reject a known geographic veto through the shared service
  guard, including callers without a source registry. No automatic submission is
  enabled. The workspace shows the persisted evidence and query reasons, offers
  inspection for excluded roles, and keeps personal authorization separate.
- Validation so far: **466** focused backend tests, **3** SQL integration tests,
  **623** complete frontend tests, frontend types/lint/build and backend Ruff
  checks pass. Initial gzip is **117.5 KB**, with 50 chunks. All **3** Chromium
  workspace journeys pass in 10.7s against real HTTP/PostgreSQL; listings and the
  model are synthetic. The new exact prompt fixture proves typed dispatch and
  persistence, not live model search-planning quality. Complete backend regression
  and final typing validation are running.
- The previous foundation's Linux CI backend coverage run passed **4,438** tests,
  with 4 skips, 180 deselections, 8 expected failures and **87.62%** coverage.
  Its separate real-browser suite passed **116** tests, including handback.
- Remaining Phase 1 work includes complete typed salary/seniority intent,
  personal fit, full eligibility/application availability, cross-run global source
  quotas and atomic discovery/decision deduplication. Durable chat/events,
  submission grants/outcome reconciliation and the remaining issues stay open.

### 2026-10-18 — final search boundaries and stack proof

- GitHub run `39108540329` passed the actual acceptance image build/start and
  smoke: API and frontend, persisted HTTP search/preparation, and real Redis/
  Celery queued preparation. This supersedes the earlier container limitation.
- PR #5's historical run `39044374031` failed migration upgrade/downgrade,
  screenshot capture and the 87% coverage gate (86.29%). The foundation fixes
  retain the unchanged coverage threshold and pass the repaired SQL migrations,
  coverage and real-browser checks. PR #5 is still open and unchanged; this work
  is reviewed in stacked draft PR #6.
- A complete search backend run passed **4,431 tests** (23 skipped, 180 deselected,
  8 expected failures) in 313.11s, with **87.58%** statement+branch coverage.
  Backend typing passes for **348 files**, and all three architecture contracts
  pass. The temporary worktree shared the main checkout's virtualenv; final
  typing was verified from the integrated main working directory.
- Native chat search now lowers large budgets to its own cap while preserving
  smaller saved discovery/shortlist limits and zero preparation/submission
  budgets. A zero discovery budget makes no source request. Partial detail
  checks remain partial even if every result is excluded. The detail drawer
  preserves the selected eligibility country when refreshing evidence.
- After these boundary changes, **473** focused backend tests pass, including
  the source-less worker preparation veto and stale screening invalidation.
  All **3** real HTTP/SQL/Chromium workspace journeys pass in 11.0s, including
  country-preserving refresh; frontend types/lint and 16 workspace tests pass.
  A clean complete backend rerun for the final boundaries is running.

### 2026-10-18 — atomic rediscovery and candidate decisions

- The clean integrated search rerun on `84c3ac0` passed **4,438 tests**, with 23
  skips, 180 deselections and 8 expected failures in 314.70s. Statement+branch
  coverage was **87.63%**, above the unchanged 87% gate.
- SQL job upsert now uses PostgreSQL's existing candidate/fingerprint unique
  constraint atomically. Simultaneous first discoveries return the original owned
  identity. The discovery store preserves status in the conflict update itself,
  avoiding an earlier read that could be stale. Discovery writes acquire job
  locks in fingerprint order and return records in the caller's order.
- Shortlist/unshortlist use an owned status compare-and-set that writes only
  status. An intervening terminal transition returns a conflict; two requests
  reaching the same desired state remain idempotent. Fresh source fields cannot
  be overwritten by a stale shortlist record. Memory repositories mirror the
  status contract and collapse repeated staged upserts before commit.
- Native result screening now reads the existing `job_not_interested` store
  after detail I/O. Repeating a search retains the same ID and the candidate's
  reason, with a separately inspectable exclusion rather than another suggestion.
  No new decision table or policy engine is introduced.
- Real PostgreSQL tests hold an initial insert uncommitted while a second search
  writes, retain a stale ORM row across a concurrent shortlist commit, and pause
  actual HTTP shortlist requests while a different transaction changes source
  details/status. They also verify foreign-candidate status refusal and a saved
  dismissal across rediscovery. **440** focused SQL/job/HTTP/memory regressions
  pass in 12.50s; all **3** real workspace browser journeys pass in 10.4s.
  Ruff, formatting and all three architecture contracts pass. Final integrated
  typing/full regression and Linux CI are pending for this last slice.
- This closes concurrent exact-fingerprint writes and shortlist field conflicts.
  Cross-source identity reconciliation, explainable fuzzy merges and duplicate
  external submissions across workers/campaigns remain separate roadmap work.

### 2026-10-18 — final integrated regression results

- Clean complete backend check on `e49a3bc`: **4,446 passed**, 23 skipped,
  180 deselected and 8 expected failures in 335.57s. Statement+branch coverage
  is **87.62%**, above the unchanged 87% gate. Native PostgreSQL, Redis and
  Chromium were used; container-specific fixtures remain skipped locally.
- Backend strict mypy passes for **348 files**; all three architecture contracts,
  repository-wide pre-commit, Ruff and formatting pass. The complete frontend
  suite passed **623** tests; final frontend types/lint, 16 workspace regressions
  and production build pass (117.5 KB initial gzip, 50 chunks).
- Final source changes pass all **3** workspace acceptance journeys in 10.4s.
  The full existing frontend E2E suite passes **125** tests, with its 9 existing
  skips, in 4.2m on a fresh throwaway database and separate API/ATS ports. The
  command matches CI's `--update-snapshots`; generated images are discarded, and
  this run does not establish comparison with historical pixel baselines.
- Published search revision `84c3ac0` passed Linux CI backend coverage: **4,457**
  tests, 4 skips, 180 deselections, 8 expected failures and **87.75%** coverage;
  its separate Chromium suite passed **116** tests. The run (`39109103694`)
  completed successfully, including frontend checks, the complete container
  HTTP/queue smoke, all 3 workspace journeys and **125** legacy browser checks
  (9 existing skips, 5.9m). Phase 0's baseline acceptance is verified. Credentialed
  LLM/eval suites remain excluded from default CI; live checks require explicit
  opt-in and test-account credentials, and were not executed here. The final
  concurrency commit still needs its own Linux run.
- All four planning issues remain open. Next work remains complete search intent/
  fit/eligibility, durable queued chat and reconnectable events, bounded submission
  grants and uncertain-outcome reconciliation, provider credentials/MCP browser
  integration, complete review UI, scheduling/tracking and voice.
