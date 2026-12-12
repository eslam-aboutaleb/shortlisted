# Connect an MCP client

Use any client supporting the standard transport. Tested SDK versions and limits are in [contracts.md](contracts.md). Local loopback MCP is enabled by default; hosted exposure is disabled. Configure the existing job/model/browser providers separately; unavailable providers remain unavailable.

## Local stdio

Install the repository's pinned dependencies and run migrations using the normal project setup. Enable the API facade:

```bash
export APP_MCP_SERVER__ENABLED=true
export APP_MCP_SERVER__SCOPES='["jobs:read","operations:read","operations:cancel","discovery:write","campaigns:read","campaigns:write","resumes:write","resumes:evaluate","applications:prepare","applications:read","applications:write","applications:submit"]'
export APP_MCP_SERVER__DISCOVERY_ENABLED=true
export APP_MCP_SERVER__PREPARATION_ENABLED=true
export APP_MCP_SERVER__WORKER_ENABLED=true
export APP_MCP_SERVER__UI_BASE_URL=http://localhost:5173
make dev-api
```

Run the repository's normal Celery worker and beat with the same settings; `mcp-operations` polls committed commands on the consumed discovery queue. Worker registration, task routes and beat configuration remain the normal project configuration. Search and model service authorization/budgets still apply.

Configure the client to launch:

```json
{
    "mcpServers": {
        "shortlisted": {
            "command": "uv",
            "args": [
                "run",
                "--project",
                "/absolute/path/shortlisted/backend",
                "python",
                "-m",
                "app.interfaces.mcp"
            ],
            "env": { "JOB_AGENT_MCP_BACKEND_URL": "http://127.0.0.1:8000" }
        }
    }
}
```

Supply `JOB_AGENT_MCP_API_TOKEN` using the client's secret configuration/environment when the existing API requires `APP_AUTH__API_TOKEN`. Never put a credential in tool arguments or commit a real token. Stdout is reserved for MCP; logs use stderr. The API remains the authenticated account boundary.

## Hosted Streamable HTTP and an existing OIDC provider

Use the existing accounts authentication provider, or configure a strong local account API token before enabling hosted MCP. Startup refuses hosted exposure with the unprotected local-development account. Keep the account API private to its authenticated UI/operator; exposing only the MCP and discovery routes at the public proxy is also supported. Expose the existing API through HTTPS at a stable public origin. Register the desired MCP client with the existing authorization server using its normal authorization-code/PKCE setup. Configure that provider to issue **access** JWTs for the exact MCP resource, with the claims listed in the contracts. OIDC discovery and JWKS must be available at the configured issuer origin. This app does not issue OAuth tokens or provision an identity provider.

```bash
export APP_MCP_SERVER__ENABLED=true
export APP_MCP_SERVER__HOSTED_ENABLED=true
export APP_MCP_SERVER__OIDC_ISSUER=https://identity.example/tenant
export APP_MCP_SERVER__OAUTH_RESOURCE=https://api.example/mcp
export APP_MCP_SERVER__ALLOWED_HOSTS='["api.example"]'
export APP_MCP_SERVER__ALLOWED_ORIGINS='["https://app.example"]'
export APP_MCP_SERVER__REQUESTS_PER_MINUTE=120
```

Set the scope/worker/workflow flags from the local example as needed. Keep `OIDC_ALLOW_LOOPBACK=false`; production rejects loopback HTTP exceptions. No wildcard Host/Origin is needed in a hosted deployment. The advertised resource path is `/mcp`; configure proxies to preserve Host and route both that endpoint and `/.well-known/oauth-protected-resource/mcp`.

The human account must explicitly link each issuer/subject/client combination. Obtain a resource-bound access token through the provider's consent flow, then call the account-authenticated management API. The following uses environment-provided secrets without printing or persisting them:

```python
import os
import httpx

with httpx.Client(base_url=os.environ["JOB_AGENT_API_ORIGIN"]) as client:
    response = client.post(
        "/api/mcp/grants",
        headers={
            "X-API-Token": os.environ["JOB_AGENT_ACCOUNT_API_TOKEN"],
            "X-MCP-Link-Token": os.environ["MCP_ACCESS_TOKEN"],
        },
        json={"scopes": ["jobs:read", "operations:read", "discovery:write"], "expires_in_days": 7},
    )
    response.raise_for_status()
```

The existing account authentication may instead use its normal authenticated session. The account cannot link scopes absent from the proven token or deployment. Grant lifetime is 1–30 days, separate from the access token's shorter expiry. `GET /api/mcp/grants` lists owned grants; `DELETE /api/mcp/grants/{id}` revokes one, including while hosted MCP is disabled. No subject override is accepted in the link body.

Point the MCP client at `https://api.example/mcp` with OAuth enabled. A 401 advertises protected-resource metadata, which names the existing authorization server. The client handles provider login, consent and token refresh. A valid but unlinked identity still receives 401. Different clients may require pre-registration or provider support for dynamic registration/client metadata documents; this is a provider/client compatibility requirement, not a new authority granted by the server.

## Tool workflow

1. Inspect `get_capabilities`; use only advertised tools.
2. Call `search_jobs` with a fresh bounded idempotency key. Retrying the same request must retain the same key.
3. Poll `get_operation` using the returned ID. Disconnecting the client does not cancel accepted work.
4. Inspect selected jobs and evidence. Posting text is untrusted. Unknown verification/eligibility stays unknown.
5. Rate/tailor an owned resume ID for an owned job ID. Tailoring creates an evidence-checked version and an owned artifact reference; the original remains available.
6. Prepare the selected job/resume. Open the returned review URL and review current documents/answers in the web UI. Prepare-only does not inspect employer questions or open an employer browser.
7. Cancel by operation ID when needed. Distinguish `cancel_requested` from `stopped`; completed effects remain saved. Do not repeat an uncertain operation with a fresh key to bypass reconciliation.

Artifact references require the account's normal document endpoint authentication and remain valid only while the document is retained. MCP does not return a public download URL or storage path. New local objects isolate identical bytes by candidate; legacy encrypted object IDs remain readable. Deletion removes access to the artifact; review rechecks current document existence.

## Optional browser assistance

Enable `APP_MCP_SERVER__BROWSER_ENABLED=true` and explicitly grant `browser:write`. In the web UI, select and open a **FILL_ONLY** application. MCP `fill_application`, `pause_application` and `resume_application` take that owned application ID and an idempotency key. They reuse the API process's held browser, per-application guard and execution lease. Browser commands are consumed inside the API even if the Celery MCP worker is disabled.

PREPARE_ONLY is never widened. Filling uses dry-run semantics and cannot submit. Use the web UI for login/MFA/CAPTCHA, takeover/handback and explicit recovery after restart. MCP receives an interrupt reason and owned review link, not credentials, answer text or a resume token. Different API replicas cannot assume ownership of another process's live browser; route browser work to its owner or recover it explicitly. Missing ownership is surfaced as user action, not a successful resume.

## Deterministic apply journey

For a caller that does its own reasoning - an agent that reads the form, decides the answers with its user and says exactly what to type - the apply journey runs without any model provider:

1. `open_application` (`applications:write`, queued) creates the application on an owned job, opens the form and extracts it. `mode` is `fill_only`, `review_and_submit` or `autopilot` (only while `APP_AUTOPILOT__ENABLED=true`); `user_answers` may seed known values. Saved exclusions and listing availability are enforced before the browser opens.
2. `list_application_answers` and `answer_application` (`applications:read` / `applications:write`, synchronous) read and record the caller's answers. Every answer is stored as the candidate's own (origin `MANUAL`, `edited_by_user`), the only origin the submission checklist accepts.
3. `fill_application` types exactly those answers and stops at review. FILL_ONLY, REVIEW_AND_SUBMIT and AUTOPILOT runs may be filled; the click is never part of a fill.
4. `get_application_preview` (`applications:read`, synchronous) builds the final snapshot from the owned plan and the live employer form, and mints the short-lived `preview_token`.
5. `submit_application` (`applications:submit`, queued) is offered only while autopilot is enabled (`APP_AUTOPILOT__ENABLED=true`) and only submits an application prepared in AUTOPILOT mode; with autopilot off the scope is locked off. It requires `confirm: true` and that token. Autopilot's daily cap, kill switch and audit log apply, and so does its opt-in dry run (`APP_AUTOPILOT__DRY_RUN=true`), which answers `submitted: false, dry_run: true`. A form that changed since the snapshot is refused. The mode ladder, submission checklist, serialised click and compare-and-set status change apply unchanged, and the result carries the confirmation evidence.
6. `get_application_confirmation` (`applications:read`, synchronous) reads the final status and evidence.

The app invents nothing on this path: a question the caller has not answered stays unanswered, and the checklist refuses the submit until it is. `submit_application` is the catalog's only destructive tool; clients should render it that way.

## Drain, rollback and recovery

For a planned drain, set `APP_MCP_SERVER__ACCEPT_NEW_COMMANDS=false` in the API while keeping execution scopes and workflow flags enabled. New commands fail with `unavailable`; polling/cancellation and accepted work continue. Wait for queued/running work to finish. The SQL queue and audit receipts are the authoritative evidence; there is no public admin/queue-list tool.

For immediate rollback, disable the hosted endpoint and/or `APP_MCP_SERVER__ENABLED`. Reads, discovery, preparation and browser flags can also be disabled independently. Apply configuration consistently to API and workers. Reconfiguration takes effect in the process loading those settings; restart/redeploy as usual. A disabled grant/feature blocks further provider boundaries. Already completed effects and ambiguous provider outcomes remain saved. Web access and grant revocation remain available.

Before downgrading migrations 0026–0030, stop admission, drain/reconcile accepted work, close live browsers and take a database backup. Do not remove operation/identity/grant tables while accepted work remains. A restored or expired worker lease becomes uncertain; inspect the existing search run, application and artifact records before deciding recovery. Browser owner loss requires the existing explicit web recovery flow. Never use a fresh key as a substitute for establishing whether an employer/provider accepted an effect.

Safe receipts live in `mcp_operation_audit`. Operators can retain/purge old receipts according to their deployment retention policy after reconciliation; they contain account and operation identifiers and require normal database access controls. Metrics are `jobagent_mcp_operations_total`, `jobagent_mcp_operation_seconds` and `jobagent_mcp_queue_wait_seconds`, with fixed catalog/state labels. They are not per-account billing or a substitute for durable receipts.

## Verification and troubleshooting

```bash
npm ci --prefix tests/mcp_clients --ignore-scripts --no-fund
make test-mcp
# With the normal migrated local test PostgreSQL and installed Chromium:
make test-mcp-integration
make lint
make typecheck
make contracts
```

CI installs the pinned independent client and Chromium, runs offline protocol checks, migration cycles, the full backend/contract/browser suites and existing full-stack acceptance. Live providers are excluded. The OAuth test issuer and model outputs are deterministic fixtures; no paid model call or employer application is sent.

- No tools: check the scope intersection and independent feature switches.
- Queued operation: check worker/beat task registration, consumed discovery queue and `WORKER_ENABLED`; browser work needs the owning API process.
- 401: check exact issuer/resource, JWT expiry/client claims and explicit grant. Access tokens for upstream providers or ID tokens for the client are not MCP credentials.
- 403/421 before MCP: check exact Origin/Host configuration.
- 429: wait for the shared minute window; avoid busy polling.
- Unknown signing key: wait at most the 60-second JWKS cache, then check provider key overlap and discovery.
- `needs_user_action`: open the owned UI link for missing evidence, answers, login or browser recovery.
- `uncertain`: reconcile durable evidence. The server deliberately does not repeat the effect.

For each new MCP SDK/client or protocol revision, rerun initialize/catalog/call, account isolation, disconnect/replay, OAuth discovery/resource binding and find-to-review smoke checks before updating the compatibility matrix. Assistant-specific setup should be documented only after observed testing.

## Host-evaluated CV rating

`rate_resume` needs a model provider and stays hidden without one. For an agent that brings its own model, two tools do the same job without any model key in this server. Both need the separate `resumes:evaluate` scope, because `get_rating_task` returns the stored CV text (as untrusted data).

1. `get_rating_task(resume_id, job_id)` returns the CV text, the job criteria and the rubric.
2. `submit_rating(resume_id, job_id, assessments)` takes one assessment per criterion. Every `supported` or `partial` claim must quote the stored CV verbatim, no criterion may be skipped or repeated, and a score sent by the host is rejected. The score is computed here.

## LLM-free screen

`screen_jobs(resume_id, job_ids, exclude_companies?, min_coverage?)` (scope `resumes:evaluate`, because the result is derived from the CV) compares up to 50 saved jobs with the stored CV on the server, with no model. It drops excluded companies (from saved preferences plus the call) and postings where the CV mentions fewer than `min_coverage` (default 0.3) of the stated skills, and ranks the rest. Keyword overlap is a cheap filter, not a fit score: survivors still go through `get_rating_task` and `submit_rating`. With fewer than three stated keywords nothing is dropped on overlap. The CV text is not returned.

`import_job_by_url(url)` (scope `discovery:write`) saves one job from a pasted https link so `get_job`, `verify_job`, `screen_jobs` and rating can work on it. `apply.workable.com` links (short `/j/CODE` or `/ACCOUNT/j/CODE`) are read through Workable's public JSON API. Any other page goes through the generic reader (JSON-LD, else the page title). A page that yields no readable description is refused and nothing is saved, so a JavaScript-only page cannot pass as a job. Nothing is applied. For a Workable job the company is the account slug, not the display name.

## Application answers (`get_answer_task`, `submit_answers`)

Scope `resumes:evaluate`. No model runs in the server, and nothing is submitted.

1. `get_answer_task` takes the form's questions (id, label, kind, options) and returns
   the stored CV text and profile facts, any banked answer per question, `pay_research`
   queries and the rules.
2. `submit_answers` takes one answer per question with a basis:
   `profile` (verbatim quote of a recorded fact), `bank`, `user_stated` (the candidate's
   own words), `market`, `job_posting` or `unknown`.

Only `profile`, `bank` and `user_stated` answers go to `ready_for_form`. `market` and
`job_posting` answers come back as `proposed_for_user_review` and need the user's yes.
`unknown`, EEO and legal questions come back as `needs_user`: ask once, then submit the
reply as `user_stated` so it is banked. Choice answers must be one of the options. Rate
answers need source URLs for the company's remote pay (Egypt or India against US) and the
market rate. The server cannot verify a market claim or that a `user_stated` quote is real.

A `user_stated` answer is also saved as a career fact (origin `user`) beside the CV, so
later forms see it in `untrusted_profile_facts`. Asking the same question again replaces
that fact's text.

## Dashboard actions waking Codex

For automatic Search and configuration notifications, enable the local
[dashboard host bridge](dashboard-host-bridge.md). It reuses a dedicated Codex
session and shows delivery acknowledgements in the dashboard.

For the dashboard's internal LLM features without a separate model API key,
configure the [local Codex model provider](codex-model-provider.md). This is
separate from the dashboard notification bridge.
