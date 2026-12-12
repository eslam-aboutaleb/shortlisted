# Shortlisted

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**A job-hunting plugin for the AI agent you already use.** It is not a standalone
agent. You connect it to Claude Code or Codex (or any MCP client), and your agent
uses its tools to find roles, screen and rate them against your CV, prepare
applications and answer form questions. The plugin runs on your computer, has a
**web dashboard** for your CV, settings, standing answers and review, and has an
opt-in **autopilot** option for hands-off runs.

Two properties shape every design decision:

- **You choose who submits.** There are two modes. In the default **review
  mode** nothing is submitted without you: the plugin prepares an application to
  `READY_FOR_REVIEW` and a human clicks Submit (or confirms a preview). In the
  opt-in **autopilot mode** you approve in advance, and the plugin submits on
  its own without asking each time. Autopilot is off until you turn it on.
- **Nothing is invented about you.** Every claim in an application is verified
  against your own CV text by a deterministic check before it can be used. An
  unverified claim blocks the field rather than reaching an employer.

## What you get

- **Plugin tools (MCP):** search, screen, rate, prepare, answer forms, open the apply page.
- **Dashboard:** upload your CV, set targets and standing answers, switch job feeds and agent access, review every application with its evidence.
- **Autopilot (opt-in):** your agent runs the whole chain on its own, answers forms and asks you only what it cannot know. See [Autopilot](#autopilot).

## See it working

Your agent does the judging; the dashboard shows what it decided and lets you
overrule it.

![A real stdio MCP session: the host agent pulls a batch with get_fit_task and returns its verdicts with submit_fit](docs/images/plugin-session.png)

![Recommended jobs on the dashboard, each card labelled with the host agent's own score](docs/images/recommended-jobs.png)

Both screenshots come from a local run of the real app, driven through the real
MCP server. The postings in them are test fixtures, not live results.

## User guide

### 1. Install

You need Python 3.12 (managed by `uv`), Node 22, pnpm 12.8.1 and Docker Desktop
(PostgreSQL 16 with pgvector, and Redis). Versions and notes are in the
[development guide](docs/development.md#requirements).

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
(see step 3). The free job sources (Remotive, Arbeitnow, Remote OK, Himalayas, We Work
Remotely, plus the experimental Wuzzuf and Bayt) are on by
default, so search works with no configuration. You can switch feeds, and the
scopes a connected agent holds, on the dashboard: **Settings, Job sources and
agent access**. Secrets and infrastructure settings are in the
[documentation](docs/README.md).

![Settings: free job feeds on the left of each switch, and the scopes a connected agent may use](docs/images/settings-sources.png)

### 3. Connect it to Claude Code or Codex

The plugin is an MCP server. It is on by default on your computer, with no
environment variables to set. Start it first with `make dev` (the API must be
running), then register it with your agent. Use the absolute path of your
checkout in place of `/absolute/path`.

**Claude Code**

```bash
claude mcp add --transport stdio --scope user \
  --env JOB_AGENT_MCP_BACKEND_URL=http://127.0.0.1:8000 \
  shortlisted -- \
  uv run --project /absolute/path/shortlisted/backend python -m app.interfaces.mcp
```

Then run `/mcp` inside Claude Code to check that `shortlisted` is connected.
(`--scope user` makes it available in every project; drop it to keep it to the current one.)

**Codex**

```bash
codex mcp add shortlisted \
  --env JOB_AGENT_MCP_BACKEND_URL=http://127.0.0.1:8000 -- \
  uv run --project /absolute/path/shortlisted/backend python -m app.interfaces.mcp
```

Or add it to `~/.codex/config.toml` yourself:

```toml
[mcp_servers.shortlisted]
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
access**. Job search works out of the box: the free sources (Remotive, Arbeitnow, RemoteOK, Himalayas, We Work Remotely and the experimental Wuzzuf and Bayt) are on in `.env.example`. Small models work too: the plugin holds the workflow, the eligibility
checks and the submission rules, and the agent only calls tools and writes answers.
Host requirements and size budgets are in
[docs/mcp/host-requirements.md](docs/mcp/host-requirements.md).

### Parse a CV without a separate model key

Upload your CV in the local dashboard, then ask the connected agent to call
`get_cv_parse_task` and `submit_cv_parse`. Shortlisted extracts and pages the text
locally; the agent only classifies line IDs. Shortlisted validates and saves the
profile and evidence. Later calls reuse the saved profile without returning the
CV again. See [compact CV parsing](docs/mcp/host-requirements.md#compact-cv-parsing).
Browser navigation, form filling and PDF rendering run in Shortlisted's own
Playwright runtime.

### Autopilot

Autopilot is an option, off by default. It changes one thing: who submits.

| | Review mode (default) | Autopilot |
|---|---|---|
| Prepares and fills the form | yes | yes |
| Submits | only after you press Submit or confirm a preview | on its own, no per-application approval |
| How you turn it on | nothing to do | your standing opt-in, below |

With autopilot your connected agent runs the chain end to end without prompting:
`search_jobs`, `screen_jobs`, `submit_rating`, `prepare_application`,
`submit_answers`, `answer_pending_questions`, `get_apply_route`,
`open_application`. It answers form questions from your CV and recorded facts,
asks you once for anything it cannot know, and remembers the answer. **When
autopilot is on, applications are submitted without asking you each time.**
Your approval is the standing opt-in you give in advance.

Set it in `.env` (these are environment variables, not dashboard settings):

```
APP_APPLICATIONS__DEFAULT_MODE=AUTOPILOT
APP_AUTOPILOT__ENABLED=true     # master switch; AUTOPILOT refuses to run without it
# APP_AUTOPILOT__DRY_RUN=true  # opt-in: fills the form, stops before the click, writes an audit receipt
APP_AUTOPILOT__DAILY_CAP=10     # optional, 1-100 submissions per day
```

Limits that always apply: the optional daily cap (none by default), a kill switch (a stop file or the UI toggle) that halts every attempt,
and an append-only audit log of each action. A CAPTCHA, login or security code is
never solved or bypassed: the agent fills what it can, stops, and hands the page
to you.

Autopilot works from inside the app and through the MCP plugin. The
`applications:submit` scope, and with it the `submit_application` tool, exists
only while `APP_AUTOPILOT__ENABLED=true`; with autopilot off it is locked off and
never offered. Over MCP the agent opens the application with `mode: autopilot`,
fills it, reads `get_application_preview` and calls `submit_application` with
that preview token. It can only submit an application prepared in AUTOPILOT mode,
and the same daily cap, kill switch, optional dry run and audit log apply as in the app.
The dashboard can still switch the scope off. See [docs/features.md](docs/features.md)
for the full settings.

### 4. Onboarding

The first visit starts an eight-step wizard: upload your CV, then target
roles, locations and remote type, salary, per-cycle application cap, excluded
companies and filters. A review screen shows the whole draft before anything
runs. Remote jobs are never dropped by screening.

### 5. Review before submit

In the default review mode an application is prepared to `READY_FOR_REVIEW` and
stops. Open **Applications**, pick one, and read every answer next to the
evidence from your own CV. In review mode nothing is submitted until you press
Submit (autopilot, above, is the only mode that submits without asking). If an employer form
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
| `make up` fails: port 5432 or 6379 in use | Another database is using the port. See the ports note in the [configuration guide](docs/configuration.md#ports). |
| `bootstrap.sh --check` reports a missing tool | Install the named tool (Python 3.12 via `uv`, Node 22, pnpm via `corepack`) and re-run it. |
| API refuses to start on a non-loopback host | It only listens on your computer by default. See the [configuration guide](docs/configuration.md). |
| MCP client sees no tools | Make sure `make dev` is running, that `JOB_AGENT_MCP_BACKEND_URL` points at the API, and that the scopes you need are switched on in Settings, Job sources and agent access. |
| A tool call returns `invalid_arguments` | The arguments did not match the tool schema; nothing was saved. Call the tool again with valid arguments. |
| Search or an operation never finishes | Start the Celery worker and beat (`make dev` does); queued MCP operations are polled by the worker. |
| No jobs found | Check the feeds are on in Settings, Job sources and agent access, or import a job by URL. |

## More

- [Documentation](docs/README.md): architecture, configuration, features, privacy, development commands and the test gates.
- [Connect an MCP client](docs/mcp/integrations.md) and the [tool contracts](docs/mcp/contracts.md).

## Privacy

Everything stays on your computer. The app only listens on loopback, your CV
and answers are encrypted at rest. In review mode (the default) nothing is sent
to an employer without you pressing Submit. If you turn on autopilot, it submits
without asking each time, within the daily cap and kill-switch limits.

## License

[MIT](LICENSE). Copyright (c) 2026 Eslam Aboutaleb.
