# AGENTS.md

Guidance for AI coding agents (Claude Code, Codex, Cursor, Copilot and others)
working in this repository. For humans, `README.md` and `docs/` cover the same
ground in more detail.

## What this project is

A local-first, single-candidate job search and application agent. Two
properties shape every design decision and must survive every change:

- **Nothing is submitted without the candidate.** `OperationMode` is a ladder
  (`SEARCH_ONLY` -> `PREPARE_ONLY` -> `FILL_ONLY` -> `REVIEW_AND_SUBMIT`, see
  `backend/app/domain/ports/__init__.py`). Even the top rung submits only after
  a human presses Submit and that request carries its own fresh approval.
  Queued workers deliberately stop at the review page. Do not add an
  unattended-submission path.
- **Nothing is invented about the candidate.** Every claim in an application is
  verified against the candidate's own CV text by a deterministic check; an
  unverified claim blocks the field. A planner built without the check refuses
  to run, and that property must not depend on call sites remembering it.

Related conventions you will see everywhere: fail closed (an uncertain state is
reported as uncertain, never as success), honest docs and tests (a test that
cannot prove a thing says so), and compliance with each source's terms (no
CAPTCHA solving, no anti-bot evasion, per-source rate limits).

## Layout

- `backend/app/` - the Python service. `domain/` stays framework-free (enforced
  by `lint-imports`); `application/` holds use cases; `infrastructure/` holds
  adapters (sources, browser, DB, LLM gateway); `interfaces/` holds the API.
- `frontend/` - React + TypeScript (TanStack Router/Query, Vitest).
- `tests/` - `unit/`, `integration/` (real Postgres + Redis), `browser/`
  (Playwright Chromium against the fake ATS), `contract/`, `ci/`, `evals/`,
  and `fixtures/` (shared test doubles - add one only when two or more suites
  share its shape).
- `scripts/` - dev tooling, including `prepush.sh` (see below).

## Checks (run them before pushing)

Everything is a `make` target:

    make lint            # ruff + frontend eslint/prettier
    make typecheck       # mypy --strict + tsc
    make contracts       # import-linter: domain stays framework-free
    make test            # unit + integration (needs Docker for services)
    make test-browser    # Playwright suite (needs xvfb)
    make secrets         # no secret-looking strings in tracked files

There is also a pre-push gate that runs the fast tier of the above and blocks
the push on red; activate it once per clone:

    git config core.hooksPath .githooks

`PREPUSH_FULL=1` makes the gate run the full CI battery locally. Bypass a
deliberate push with `git push --no-verify`.

## Testing rules

- Never mock the thing under test. Fakes replace ports (sources, FX, buses,
  LLM), not the code being verified; shared ones live in `tests/fixtures/`.
- Browser and integration suites use real services (Postgres, Redis, Chromium
  under `xvfb-run`), matching `.github/workflows/ci.yml`.
- LLM/eval-marked tests need real provider keys and run nightly, not on PRs.

## Style

- Python: ruff, strict mypy, `from __future__ import annotations`, comments
  that explain *why*, in the codebase's measured voice (no hype).
- TypeScript: `pnpm lint` / `pnpm typecheck`; test updates that touch React
  state belong inside `act()`.
