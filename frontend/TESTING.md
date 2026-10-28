# Production fixture isolation

Implements [issue #19 (P0, implementation priority 01)](https://github.com/eslam-aboutaleb/job-hunting-assistant/issues/19).

Production and ordinary development now use the configured backend regardless of
browser storage or query parameters. Vite eliminates the E2E bootstrap import
from every build; a build-time module guard rejects fixture/MSW imports. The
historical worker asset is no longer published with the app.

Before authentication or rendering, ordinary startup unregisters only this app's
historical `mockServiceWorker.js` registration at its exact base scope. A document
still controlled by that worker reloads before reading candidate data. Cleanup
failure shows a startup error instead of continuing under a stale interceptor.
Unrelated service workers, browser storage and caches remain intact.

## Local targets

From `frontend/`:

| Command                      | Target                                                                       |
| ---------------------------- | ---------------------------------------------------------------------------- |
| `pnpm dev`                   | Real API; storage cannot activate MSW                                        |
| `pnpm dev:e2e`               | Explicit E2E dev target; tests may opt into fixtures with `job-agent.msw=on` |
| `pnpm build && pnpm preview` | Production artifact; real configured API only                                |
| `pnpm test:e2e:mocked`       | Isolated fixture/browser-route tests on port 5174                            |
| `pnpm test:e2e:real`         | Real API shell/performance checks on port 5173                               |
| `pnpm test:e2e`              | Both browser projects                                                        |
| `pnpm test:e2e:production`   | Production build/preview, real API and SQL, local scripted source/model      |

Fixture sessions show a fixed **Test fixture** indicator. Ordinary sessions
display backend data or the existing error/empty states; they never fall back to
fixture jobs. Product visual comparisons temporarily hide only the harness
indicator during capture; the fixture regression captures it at 375/834/1440 px.

The real and production suites need a migrated, disposable PostgreSQL database
with pgvector and the repository's normal test service prerequisites. The
acceptance/production defaults use `jobagent:jobagent@127.0.0.1:5432/jobagent`.
Use `E2E_DATABASE_URL` (asyncpg) and `E2E_DATABASE_SYNC_URL` (psycopg) to select an
isolated local test database. Run Alembic against that same database first.
Never point these suites at candidate production data.

The production browser harness serves two synthetic legacy worker scripts to
reproduce an upgrade. These endpoints exist only in
`scripts/preview-production-tests.mjs`, outside the deployed artifact and normal
`pnpm preview`; no API response is supplied by that harness. Production tests seed
jobs through real assistant/search services and compare persisted API IDs with
browser results. The offline case injects a browser connection refusal at the
API boundary rather than stopping the shared API process.

## Requirement-to-test matrix

| Requirement                                                                    | Verification                                                                                                                                          |
| ------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| Production excludes handlers, bootstrap and worker asset                       | `production-import-boundary.test.ts` builds and inspects emitted sources/assets; Vite `fixture-boundary` guard rejects fixture imports                |
| Storage flag cannot activate mocks                                             | `production-no-msw.spec.ts::cannot_activate_mocks_from_local_storage` compares real persisted job IDs before/after refresh                            |
| Query/replayed flag cannot activate mocks                                      | `::cannot_activate_mocks_from_query_or_devtools_replay` also asserts zero service-worker responses                                                    |
| Stale worker retired, other data preserved                                     | `::stale_msw_registration_is_cleaned_safely` proves the legacy interceptor works first, then verifies real jobs, unrelated registration/cache/storage |
| Offline backend remains an error                                               | `::offline_backend_does_not_look_successful` verifies visible failure and zero real/fixture cards                                                     |
| Explicit fixtures remain usable                                                | `msw-test-build.spec.ts::fixture_mode_is_explicit_and_deterministic` checks exact fixture IDs, marker, reload and three viewport captures             |
| Exact scope, waiting workers, base path, cleanup failure, unrelated controller | Five `retire-test-worker.test.ts` cases                                                                                                               |

CI runs the production-browser target before the ordinary browser suites and
uploads both sets of failure artifacts. CI no longer regenerates visual baselines.

## Validation on 2026-10-26

| Check                                                       | Result                                                                                                                                 |
| ----------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `pnpm test`                                                 | 62 files, 629 tests passed                                                                                                             |
| `pnpm typecheck`, `pnpm lint`                               | Passed                                                                                                                                 |
| `pnpm test:e2e:production` (includes `pnpm build`)          | 4 passed against an isolated migrated PostgreSQL database                                                                              |
| `playwright.acceptance.config.ts`                           | 3 passed against real API/SQL and scripted providers                                                                                   |
| Fixture marker/reload/captures and accessible-control rerun | Both passed                                                                                                                            |
| Full `pnpm test:e2e`                                        | 103 passed, 9 existing skips, 22 visual failures, 1 trace-cleanup failure; the trace failure passed after isolating output directories |
| Unchanged HEAD `115a93a` visual suite                       | Same 22 visual failures reproduced in a temporary detached worktree; no snapshots regenerated                                          |

The dashboard captured with this change is pixel-identical to unchanged HEAD
below the connection-status header. The comparison run's header differed because
its SSE backend was unavailable. This initial #19 run preceded the remaining P0 work. The later P0 run intentionally
updated and reviewed baselines, added mobile captures, and passed all 144 active
browser tests (three deprecated responsive-interaction cases remain skipped). The baseline
comparison copies and fixture captures are in ignored `test-results-production/`.

The local logs are `/tmp/job-agent-issue19-{unit,production,acceptance,browser,recheck,baseline}.log`.
An initial parallel unit run hit timing-sensitive onboarding/settings tests under
load; the final isolated full unit run passed all 629. Acceptance and production
artifact directories are now separate to prevent concurrent trace deletion.

## Deployment and rollback

The production fixture isolation change itself needs no migration. The subsequent
P0 safety work adds revisions 0021–0023; follow [P0 implementation evidence](../P0_IMPLEMENTATION.md)
for the combined deployment order. Deploy the new
frontend artifact, removing the old public worker asset. The first visit from a
controlled browser may reload once to detach its old worker. Existing saved
preferences and candidate sessions are preserved.

Reverting the startup/build changes restores the unsafe simulation switch, so a
rollback should retain the production guard and targeted worker cleanup. The
fixture dev target and test configuration can be reverted independently of
candidate data.
