# Job Hunting Assistant

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**A job-hunting plugin for the AI agent you already use.** It is not a standalone
agent. You connect it to Claude Code or Codex (or any MCP client), and your agent
uses its tools to find roles, screen and rate them against your CV, prepare
applications and answer form questions. The plugin runs on your computer, has a
**web dashboard** for your CV, settings, standing answers and review, and has an
opt-in **autopilot** option for hands-off runs.

Two properties shape every design decision:

- **Nothing is submitted without you.** By default the plugin prepares an
  application to `READY_FOR_REVIEW`; a human clicks Submit. The submit scope is
  off for connected agents.
- **Nothing is invented about you.** Every claim in an application is verified
  against your own CV text by a deterministic check before it can be used. An
  unverified claim blocks the field rather than reaching an employer.

## What you get

- **Plugin tools (MCP):** search, screen, rate, prepare, answer forms, open the apply page.
- **Dashboard:** upload your CV, set targets and standing answers, switch job feeds and agent access, review every application with its evidence.
- **Autopilot (opt-in):** your agent runs the whole chain on its own, answers forms and asks you only what it cannot know. See [Autopilot](#autopilot).

## User guide

### 1. Install

You need Python 3.12 (managed by `uv`), Node 22, pnpm 9+ and Docker Desktop
(PostgreSQL 16 with pgvector, and Redis). Versions and notes are in the
[technical README](docs/technical-readme.md#requirements).

```bash
git clone https://github.com/eslam-aboutaleb/shortlisted.git
cd shortlisted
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

### 3. Connect it to Claude Code or Codex

The plugin is an MCP server. It is on by default on your computer, with no
environment variables to set. Start it first with `make dev` (the API must be
running), then register it with your agent. Use the absolute path of your
checkout in place of `/absolute/path`.

**Claude Code**

```bash
claude mcp add --transport stdio --scope user \
  --env JOB_AGENT_MCP_BACKEND_URL=http://127.0.0.1:8000 \
  job-hunting-assistant -- \
  uv run --project /absolute/path/shortlisted/backend python -m app.interfaces.mcp
```

Then run `/mcp` inside Claude Code to check that `job-hunting-assistant` is connected.
(`--scope user` makes it available in every project; drop it to keep it to the current one.)

**Codex**

```bash
codex mcp add job-hunting-assistant \
  --env JOB_AGENT_MCP_BACKEND_URL=http://127.0.0.1:8000 -- \
  uv run --project /absolute/path/shortlisted/backend python -m app.interfaces.mcp
```

Or add it to `~/.codex/config.toml` yourself:

```toml
[mcp_servers.job-hunting-assistant]
command = "uv"
args = ["run", "--project", "/absolute/path/shortlisted/backend", "python", "-m", "app.interfaces.mcp"]
env = { JOB_AGENT_MCP_BACKEND_URL = "http://127.0.0.1:8000" }
```

**Other MCP clients** use the same command, arguments and environment variable in
their `mcpServers` JSON (example in [docs/mcp/integrations.md](docs/mcp/integrations.md)).

Then ask your agent: "Call `get_capabilities` and tell me what you can do." It
lists the tools it can see and any it is missing a grant for. The default grant
covers search, screening, rating, preparation and review links. You can change
what a connected agent may do on the dashboard: **Settings, Job sources and agent
access**. Small models work too: the plugin holds the workflow, the eligibility
checks and the submission rules, and the agent only calls tools and writes answers.
Host requirements and size budgets are in
[docs/mcp/host-requirements.md](docs/mcp/host-requirements.md).

### Autopilot

Autopilot is an option, off by default. With it, your connected agent runs the
chain end to end without prompting: `search_jobs`, `screen_jobs`,
`submit_rating`, `prepare_application`, `submit_answers`,
`answer_pending_questions`, `get_apply_route`, `open_application`. It answers form
questions from your CV and recorded facts, asks you once for anything it cannot
know, and remembers the answer. A CAPTCHA, login or security code is never solved
or bypassed: the agent stops and hands the page to you. Submitting stays a human
action unless you deliberately enable the autonomous mode in the settings
(master switch, daily cap, dry run on by default, kill switch). See
[docs/technical-readme.md](docs/technical-readme.md) for those settings.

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

[MIT](LICENSE). Copyright (c) 2026 Eslam Aboutaleb.
