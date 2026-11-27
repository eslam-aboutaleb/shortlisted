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
(PostgreSQL 16 with pgvector, and Redis). Versions and notes are in the
[technical README](docs/technical-readme.md#requirements).

```bash
git clone https://github.com/eslam-aboutaleb/job-hunting-assistant.git
cd job-hunting-assistant
bash scripts/bootstrap.sh      # toolchain and dependencies
make up                        # PostgreSQL and Redis
cp .env.example .env           # local defaults work as they are
make migrate
```

### 2. Run

```bash
make dev        # API on :8000, worker, scheduled discovery, UI on :5173
```

Open http://localhost:5173. On a loopback install there is no login screen.
No model key is required on the server: searching, screening, rating, answers
and preparation are either deterministic or evaluated by the agent you connect
(see step 3). The free job feeds (Remotive, Arbeitnow, Remote OK) are on by
default, so search works with no configuration. You can switch feeds, and the
scopes a connected agent holds, on the dashboard: **Settings, Job sources and
agent access**. Secrets and infrastructure settings are in the
[technical README](docs/technical-readme.md).

### 3. Connect an agent (MCP)

The assistant is an MCP server, on by default on loopback, with no environment
variables to set. Any MCP client that supports tool calling can drive it,
including small models: the server holds the workflow, the eligibility checks
and the submission rules, and the host only calls tools and writes answers.
The default grant covers search, screening, rating, preparation and review
links. The submit scope is off by default: submission is a human action in the
web UI. With `make dev` running, point the client at the stdio server (full example, hosted HTTP and the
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
| `make up` fails: port 5432 or 6379 in use | Another database is using the port. See the ports note in the [technical README](docs/technical-readme.md#configuration-and-secrets). |
| `bootstrap.sh --check` reports a missing tool | Install the named tool (Python 3.12 via `uv`, Node 22, pnpm via `corepack`) and re-run it. |
| API refuses to start on a non-loopback host | It only listens on your computer by default. See the [technical README](docs/technical-readme.md#configuration-and-secrets). |
| MCP client sees no tools | Make sure `make dev` is running, that `JOB_AGENT_MCP_BACKEND_URL` points at the API, and that the scopes you need are switched on in Settings, Job sources and agent access. |
| A tool call returns `invalid_arguments` | The arguments did not match the tool schema; nothing was saved. Call the tool again with valid arguments. |
| Search or an operation never finishes | Start the Celery worker and beat (`make dev` does); queued MCP operations are polled by the worker. |
| No jobs found | Check the feeds are on in Settings, Job sources and agent access, or import a job by URL. |

## More

- [Technical README](docs/technical-readme.md): configuration, secrets, developer commands, project layout, test gates.
- [Connect an MCP client](docs/mcp/integrations.md) and the [tool contracts](docs/mcp/contracts.md).

## Privacy

Everything stays on your computer. The app only listens on loopback, your CV
and answers are encrypted at rest, and nothing is sent to an employer without
you pressing Submit.

## License

This software is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE).

Commercial use, including incorporation into commercial products or services, requires a separate commercial license from the copyright holder, except for purposes expressly permitted by the license (including its Noncommercial Organizations provision). Noncommercial use, modification, and redistribution are permitted subject to the full license terms.

For commercial licensing, contact [eslam-aboutaleb](https://github.com/eslam-aboutaleb).

Third-party dependencies and separately identified third-party code retain their own licenses. This license applies only to rights the copyright holder is entitled to license. Previously granted licenses for earlier versions are not revoked by this change.

