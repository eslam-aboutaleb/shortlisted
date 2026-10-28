# Priority implementation evidence

Local implementation for GitHub issues #19, #20, #28, #27, #9, #13, #7 and #21.
No live employer applications or live evaluation workflow were run. See the test-isolation correction below for earlier provider health probes.

| Issue | Implemented behavior                                                                                                                                                                                                            | Regression evidence                                                                                                   |
| ----- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| #19   | Production cannot import fixture handlers; legacy worker cleanup runs before startup; explicit isolated fixture server                                                                                                          | `production-no-msw.spec.ts`, `msw-test-build.spec.ts`, `production-import-boundary.test.ts`                           |
| #20   | PostgreSQL candidate lock atomically reserves intersecting daily/run/application budgets before completion, structured fallback and embeddings; ambiguous charges stay reserved; unknown prices block; UI reports actual ledger | `test_llm_budget_ledger.py`, `test_llm_budget.py`                                                                     |
| #28   | Final live-value preview, expiring purpose-bound token, exact candidate/application/value hash, single-use SQL grant, durable attempt before click; YOLO rejected                                                               | `test_submission_authorization.py`, `test_applications_api.py` scoped consent and edited-value regressions, journey 7 |
| #27   | Draft clearing makes no DELETE; explicit single/all account deletion; bulk SQL includes unloaded threads and preserves other candidates; errors retain history                                                                  | `test_assistant_history_deletion.py` (26 owned threads plus foreign thread), `server-history.test.tsx`                |
| #9    | Capability registry exposes only implemented modes; unavailable modes rejected at API and disabled in UI; queued policy revisions rechecked; unattended submission false                                                        | `test_automation_api.py`, `test_policy.py`, `automation.test.tsx`                                                     |
| #13   | Four adapter providers x ten synthetic scenarios; exact locator identity, immutable step journal, persistent execution ownership, real field IDs, uncertain receipts never reported as success                                  | `test_ats_provider_matrix.py`, `test_ats_journal_lease.py`, `tests/browser/test_submission.py`, `test_submit.py`      |
| #7    | J01–J07 runnable; committed screenshots at 375/834/1440; UTC/locale/motion/fonts pinned; deliberate CSS drift rejected without changing baseline                                                                                | `journeys.spec.ts`, `visual.spec.ts`, CI baseline diff guard                                                          |
| #21   | PR offline quality gates produce denominator-aware JSON/Markdown; trusted scheduled/manual live workflow requires explicit credentials and persistent ledger; missing setup reports skipped, zero calls                         | `tests/ci/test_workflow_reachability.py`, `test_offline_quality_gate.py`, `scripts/run_offline_evals.py`              |

## Verified local results (2026-10-27)

- Backend unit/contract/CI: 3,768 passed, 4 skipped, 8 expected failures.
- PostgreSQL/Redis integration: 613 passed, 19 skipped (optional container-only checks).
- Backend browser: 155 passed; the remaining takeover test initially needed an
  explicit SQL-lease fake for its in-memory repository and passed after that fix.
  The full 15-test application-flow file was rerun after the fix.
- Frontend unit: 630 passed. Browser matrix: 144 passed, 3 existing deprecated
  responsive-interaction skips; all seven critical journeys run without skips.
- Production startup/build: 4 passed. Real API/SQL acceptance: 3 passed.
- Offline evaluations: 173 passed; no paid provider calls.
- Visual comparison: 33 screen/viewport captures plus deliberate-drift rejection.
- Backend Ruff check/format and mypy passed.

## Commands and scope

From the repository root (backend runtime checks use its own configuration):

```sh
backend/.venv/bin/pytest -c backend/pyproject.toml tests/unit tests/contract tests/ci
backend/.venv/bin/pytest -c backend/pyproject.toml tests/integration
backend/.venv/bin/pytest -c backend/pyproject.toml tests/browser -m ''
backend/.venv/bin/python scripts/run_offline_evals.py
backend/.venv/bin/ruff check --config backend/pyproject.toml backend tests
backend/.venv/bin/ruff format --check --config backend/pyproject.toml backend tests
(cd backend && .venv/bin/mypy)
pnpm --dir frontend test
pnpm --dir frontend lint
pnpm --dir frontend typecheck
pnpm --dir frontend test:e2e
pnpm --dir frontend test:e2e:production
pnpm --dir frontend exec playwright test --config=playwright.acceptance.config.ts
```

Database tests require a disposable migrated PostgreSQL database with pgvector;
set `APP_TEST__DATABASE_URL` and `APP_TEST__DATABASE_SYNC_URL`. Queue recovery
also requires Redis. Browser configs accept `E2E_DATABASE_URL` and
`E2E_DATABASE_SYNC_URL`. Use synthetic data only.

Visual updates are a deliberate local operation, followed by image review and a
comparison run. CI rejects update flags and checks baseline files are unchanged.
The new mobile baselines cover the same eleven screens as tablet and desktop.
The deliberately broken CSS test catches comparison failure and verifies the
baseline bytes remain identical.

## Operational boundaries

ATS capability evidence explicitly certifies synthetic fixtures only. Live
portal behavior remains NOT_MEASURED. Login, OTP and CAPTCHA require candidate
intervention. The browser UI journeys use stateful HTTP fixtures for UI contracts;
the backend browser and PostgreSQL suites independently exercise engine and
persistence boundaries. They do not claim a single cross-layer live-site test.

Persistent browser ownership fails closed after a worker crash. Recovery requires
stopping the old browser/worker before an operator releases its row in
`browser_execution_leases`; the app does not expire a lease and risk two browsers
acting concurrently. A browser handback re-extracts the form and checks its origin
before signed resume. Submission attempts remain durable even if the browser or
request dies after a click: reconcile employer evidence before any repeat attempt.

Ambiguous provider usage requires reconciliation with the provider's billing
record. Missing usage is never priced as free and provider SDK retries are off.
Live evaluations require the repository's trusted workflow secrets and reuse a
persistent daily budget ledger; they were not dispatched during implementation.

## Deployment and rollback

Back up the database, stop API/workers, and run `alembic upgrade head` from
`backend` before deploying the new API and frontend. Revisions 0021–0023 add the
budget ledger, scoped authorization/attempt records, ATS journal and browser
ownership. Deploy the API/frontend together because the submit contract requires
a preview and authorization ID. Resume workers after migrations.

Keep ledger, attempt and evidence records during rollback; dropping them loses
spending and duplicate-submission protection. Downgrade functions exist for a
clean disposable database, not as an instruction to discard production evidence.
Retain production fixture blocking and worker cleanup when rolling back UI code.

## Test-isolation correction

Regular browser readiness checks initially inherited the developer's local model
key and sent provider health pings. The disposable database ledger records 98
charged `openai/gpt-4o-mini` probes totaling USD 0.000408. No employer application
was submitted. The regular Playwright API configuration now explicitly blanks the
provider key and refuses to reuse an existing API server, so its isolation cannot
be bypassed by a separately running local process. Production/acceptance use the
scripted test composition. Live model evaluations were not dispatched.
