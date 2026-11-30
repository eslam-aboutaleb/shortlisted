# Architecture

One process group on your own machine: a web dashboard, an API, a queue worker,
PostgreSQL, Redis, and an optional browser that fills application forms. Nothing
is hosted, and nothing listens off loopback unless you ask it to.

The design constraint behind most of the code: the plugin has to be drivable by
a cheap host agent. So the model work — reading a CV, judging a job, writing an
answer — belongs to the agent you already run, and this repository holds the
deterministic parts: state, storage, ranking, deduplication, the browser, and
the safety gates around submission.

## Components

```mermaid
flowchart LR
    subgraph host["Your machine"]
        agent["Host agent<br/>Claude Code, Codex, any MCP client"]
        mcp["MCP server<br/>stdio: python -m app.interfaces.mcp<br/>optional Streamable HTTP at /mcp"]
        ui["Dashboard<br/>React 19 + Vite"]
        api["API<br/>FastAPI, loopback"]
        worker["Worker + Beat<br/>Celery"]
        db[("PostgreSQL 16<br/>+ pgvector")]
        redis[("Redis<br/>cache, locks, broker")]
        browser["Browser<br/>Playwright Chromium, egress allow-list"]
    end
    sources["Job sources<br/>ATS feeds and boards"]
    llm["LLM gateway<br/>optional, LiteLLM"]

    agent <-->|"tools"| mcp
    mcp <-->|"HTTP, scoped"| api
    ui <-->|"HTTP + SSE"| api
    api <--> db
    api <--> redis
    worker <--> db
    worker <--> redis
    worker --> sources
    worker --> browser
    api --> browser
    worker -.->|"only when a model key is set"| llm
    agent -.->|"optional: real-provider evals"| llm
```

The MCP server is a facade, not a second brain: every tool call becomes a
scoped HTTP request to the same API the dashboard uses, with the same
permissions and the same validation. That is why a tool and a button cannot
drift apart.

## Layers

```mermaid
flowchart TD
    IF["interfaces<br/>FastAPI, CLI, SSE, MCP"]
    APP["application<br/>use cases, DTOs, transaction boundaries"]
    DOM["domain<br/>entities, value objects, ports"]
    INF["infrastructure<br/>Postgres, Playwright, Celery, crypto, sources"]

    IF --> APP
    APP --> DOM
    INF --> DOM
    APP -.->|"through ports only"| INF
```

The rule is `interfaces -> application -> domain <- infrastructure`, and
`make contracts` enforces it with import-linter instead of code review. The
domain imports no framework, which is what lets the state machine, salary
parsing and deduplication be tested without a database.

## The application lifecycle

Every status change goes through one transition table
(`backend/app/domain/application/state_machine.py`); nothing else writes
`applications.status`. Terminal states have no outgoing edges, so a late event
cannot resurrect a finished application.

```mermaid
stateDiagram-v2
    [*] --> DISCOVERED
    DISCOVERED --> PLANNING: START_PLANNING
    PLANNING --> GATHERING_CONTEXT: START_GATHERING
    GATHERING_CONTEXT --> GENERATING_ANSWERS: START_GENERATING
    GENERATING_ANSWERS --> VALIDATING: START_VALIDATING
    VALIDATING --> PREPARING: START_PREPARING
    PREPARING --> READY_FOR_REVIEW: READY_FOR_REVIEW
    PREPARING --> DRY_RUN_COMPLETED: DRY_RUN_COMPLETED
    READY_FOR_REVIEW --> SUBMITTING: USER_APPROVED
    READY_FOR_REVIEW --> USER_DECLINED: USER_DECLINED
    SUBMITTING --> SUBMITTED: SUBMISSION_CONFIRMED
    SUBMITTING --> SUBMISSION_UNCERTAIN: SUBMISSION_UNVERIFIED
    SUBMISSION_UNCERTAIN --> SUBMITTED: SUBMISSION_CONFIRMED
    SUBMISSION_UNCERTAIN --> READY_FOR_REVIEW: RETRY
    DRY_RUN_COMPLETED --> DISCOVERED: RETRY
    SUBMITTING --> READY_FOR_REVIEW: RETRY
    SUBMITTED --> [*]
```

Every working state also carries the same five exits, drawn once here rather
than thirty times: `SKIP` to `SKIPPED`, `BLOCK` to `BLOCKED`, `EXPIRE` to
`EXPIRED`, `FAIL` to `FAILED`, `REJECT` to `REJECTED`. `DUPLICATE` is reachable
from `DISCOVERED` only. Of those exits, `SKIPPED`, `BLOCKED`, `FAILED` and
`USER_DECLINED` can come back through `RETRY`; `REJECTED`, `DUPLICATE` and
`EXPIRED` cannot.

`SUBMITTED` is only reachable with proof: the vendor's own confirmation, or the
candidate's confirmation artefact when the browser could not verify it. A run
that filled the form and stopped is `DRY_RUN_COMPLETED`, deliberately not
`READY_FOR_REVIEW`, so it can never be handed to the submission controller.

`FAILED`, `BLOCKED`, `SKIPPED` and `USER_DECLINED` all have a `RETRY` edge back
to `DISCOVERED`; `REJECTED`, `DUPLICATE`, `EXPIRED` and `SUBMITTED` are final.

## Discovery

A discovery cycle is a unit of work with a budget: it searches the enabled
sources, normalizes and deduplicates what comes back, scores it against the
candidate, and stores the result with the plan it ran under.

```mermaid
sequenceDiagram
    participant Beat as Worker / Beat
    participant Src as Source adapters
    participant App as Application layer
    participant DB as PostgreSQL
    participant UI as Dashboard

    Beat->>App: start a discovery cycle
    App->>Src: query enabled sources
    Src-->>App: postings (per-source, bounded)
    App->>App: normalize, dedupe, score
    App->>DB: postings, runs, per-source health
    UI->>DB: read jobs and the run's plan
    Note over Src,App: one failing source is recorded and skipped,<br/>it never fails the cycle
```

Each cycle records what it searched with (the run plan) so the dashboard can
say what was actually covered rather than implying full coverage.

## Host-judged recommendations

The recommended list is produced by the host agent, not by a model inside this
repository. The dashboard creates an explicit scan, and the agent pulls the
batch and returns verdicts through two MCP tools.

```mermaid
sequenceDiagram
    participant U as Candidate
    participant UI as Dashboard
    participant API as API
    participant A as Host agent (MCP)

    U->>UI: Start scan
    UI->>API: POST /api/fit-scans
    API-->>UI: scan PENDING — "waiting for the host agent"
    A->>API: get_fit_task (jobs:read)
    API-->>A: postings + judging rules
    A->>API: submit_fit (discovery:write)
    API-->>A: recorded verdicts, evaluated_by host_agent
    UI->>API: GET /api/fit-scans/latest
    API-->>UI: recommendations with scores, strengths, gaps
```

![A real stdio MCP session: get_fit_task returns the batch, submit_fit records the verdicts](images/plugin-session.png)

Nothing picks up a waiting scan on its own: the host agent has to call
`get_fit_task` and `submit_fit`. A score outside 0–100 or a verdict for a
posting that is not the candidate's is refused, and a job without a verdict is
never given an invented one.

## Storage and state

- PostgreSQL is the source of truth: candidate, jobs, applications, answers,
  scans, audit rows and compliance decisions. Migrations are Alembic, one head.
- Redis carries cache, locks, pause flags, pub/sub and the Celery broker. Losing
  it loses no committed state, but queued work stops until it is back.
- Graph state in the application engine is a cache of execution position; on
  resume the status is re-asserted from Postgres, never from the checkpoint.
- Secrets: CVs, answers and cookies are AES-256-GCM encrypted at rest, and a
  ciphertext names the key generation it was sealed under, so rotating the
  master key does not orphan stored data.

## Where the safety lives

| Concern | Enforced by |
| --- | --- |
| Status changes | one transition table; no other writer |
| Duplicate submissions | `Idempotency-Key` on the commit, decided before the browser is released |
| Unknown submission outcome | `SUBMISSION_UNCERTAIN` plus two candidate-only exits |
| Browser egress | allow-list checked before any request; loopback per port, not per host |
| CAPTCHA, login, MFA | handed to the candidate; never solved, never bypassed |
| Discovery politeness | `robots.txt` decisions surfaced in the UI, conservative rate limits, no proxy rotation or stealth |
| Model egress | explicit, shown in the UI, and off unless a key is configured |

See [features.md](features.md) for what each feature promises, and
[privacy.md](privacy.md) for what data leaves the machine.
