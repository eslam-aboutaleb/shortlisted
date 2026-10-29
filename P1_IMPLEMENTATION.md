# P1 application list and pagination

Issues #30 (priority 09) and #31 (priority 10) continue directly after the P0
batch in commit `289418a`.

## Behavior and evidence

| Requirement                 | Implementation                                                                                                                                               | Tests                                                                                            |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------ |
| Identify role/employer      | Single SQL outer join scoped by both application and job candidate; missing/foreign posting gives explicit unavailable title                                 | `test_application_summary_projection.py`, real API application-list browser test                 |
| Truthful submitted dates    | Use aware `captured_at` from stored confirmation with text and URL; never creation or a bare SUBMITTED status; unproven legacy submission displays uncertain | Projection test with deliberately incorrect legacy `submitted_at`; frontend application tests    |
| Receipt access              | Candidate-owned read-only confirmation API and one-click dialog; missing evidence is actionable, foreign record 404                                          | Projection and real API browser tests                                                            |
| Activity and primary action | Domain action mapping, attention-first server sorting; activity/submitted sorting; UTC API and candidate-local display; mode/attempt/creation under Details  | Full cursor walks for each sort, frontend application tests                                      |
| Full-dataset filters        | Server status/job/company filtering before cursor pagination; URL preserves filter/sort; query keys include parameters                                       | 95-row SQL regression and real API browser global-filter test                                    |
| Cursor scope                | Opaque composite position bound to candidate, status, job, company and sort; reject changed-query cursors; candidate scope remains in SQL                    | 95-row filter switching, new-row race and tenant isolation checks                                |
| Honest counts               | `count_available=false`, no dropdown counts calculated from a loaded page                                                                                    | API and frontend regression checks                                                               |
| Direct job association      | `GET /applications?job_id=...&limit=1&sort=activity`; validates owned job and chooses latest activity; no global-page scan                                   | Direct-lookup unit, SQL and real API browser checks; opening the job creates no application      |
| Jobs filter scope           | Remote/salary controls explicitly say “Filtering loaded results only” until #32 moves them to server semantics                                               | Jobs page unit tests                                                                             |
| Summary consistency         | Dashboard and analytics count verified submissions; timeline uses actual confirmation time                                                                   | Dashboard/analytics integration and rate unit tests                                              |
| Mobile/accessibility        | Stacked readable table rows at 375px, contextual action, keyboard sorting, axe scan and screenshots at 375/834/1440                                          | `e2e-acceptance/application-list-semantics.spec.ts`; committed application/job-details baselines |

Run the commands in [P0 evidence](P0_IMPLEMENTATION.md), plus the real API tests:

```sh
pnpm --dir frontend exec playwright test --config=playwright.acceptance.config.ts
```

The new acceptance fixture seeds synthetic SQL records only. It makes no employer
submission calls. Its 95-record population is scoped to `PaginationFixture` so it
cannot change assertions about the separate receipt fixture. The regular shell readiness probes and their recorded cost are documented in
the [P0 test-isolation correction](P0_IMPLEMENTATION.md#test-isolation-correction).

## Final local validation

- Backend unit, contract, CI and PostgreSQL/Redis integration: **4,382 passed**,
  23 skipped, 8 expected failures. A 95-record tenant/race regression also passed
  independently after adding the foreign-candidate record.
- Frontend: **631 unit tests passed**, typecheck and ESLint passed.
- Browser matrix: **144 passed**, 3 existing deprecated skips; all critical
  journeys run. The isolated real-shell rerun passed 25 tests after disabling
  inherited provider keys.
- Production startup and build: **4 passed**. Real API/SQL acceptance: **5 passed**.
- Backend Ruff check/format and mypy passed. Migration 0024 applied successfully.
- Six changed job-details/application baselines were intentionally updated locally;
  the subsequent full browser run compared all committed-baseline candidates.

## Deployment

Apply migration `0024_application_list_indexes` before rolling out the API. It
adds candidate/activity and candidate/job/activity indexes without rewriting
candidate data. This projection intentionally leaves historical records intact;
missing receipt evidence is displayed as uncertain, rather than backfilled from
creation timestamps. Keep the P0 deployment safeguards in place.

## Remaining P1 scope

This batch implements #30 and #31. Salary normalization and full server-backed job
filtering (#32) are the next P1 issue; the current remote/salary controls explicitly
name their loaded-result scope. Later P1 issues are not represented as complete.

## Continuation: #32 — global salary and remote filters

Supersedes the loaded-result limitation above. Salary/remote predicates now run
across the entire owned job stream before pagination. Candidate dismissals and
saved employer exclusions precede comparisons. Cursors bind candidate, filters
and saved-settings revision; the response explicitly declines to invent totals.

| Requirement                                          | Implementation                                                                               | Evidence                                                                                                                                           |
| ---------------------------------------------------- | -------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| Explicit amount/currency/cadence and unknown policy  | `application/job/salary_comparison.py`, jobs list API                                        | Fourteen deterministic comparison cases including S1–S10 and invalid FX                                                                            |
| Original evidence and exact Decimal threshold        | Existing `domain/job/salary_policy.py`; original salary and recorded work schedule preserved | A failing boundary regression demonstrated rounded FX falsely passing; exact multiplication now passes all 42 domain/comparison checks             |
| Filters before pagination and tenant isolation       | `application/job/listing.py`, SQL/memory `list_for_candidate`                                | Real SQL 65-row test finds later-page matches, omits onsite/foreign-candidate records and rejects changed-filter cursors                           |
| URL/defaults/validation and server query state       | `JobsPage`, `JobFilters`, `queries`, `types`                                                 | 27 jobs UI tests; numeric URL strings round-trip without embedded quotes; full frontend suite 631 passed                                           |
| Unknown/possible/confirmed labels and FX attribution | Jobs API comparison metadata and `JobCard`                                                   | Real API/SQL salary browser acceptance checks currency, cadence, unknown FX, negative input, navigation, unknown exclusion and axe at 375/834/1440 |

Validation: 43 focused backend tests passed, all six real API/SQL acceptance tests
passed, production build/bundle budget passed, backend Ruff and frontend ESLint
passed. The broader browser run passed 140 tests with three existing deprecated
skips; its four failures were the three intentionally changed jobs baselines and
a keyboard test counting controls inside a closed disclosure. The visibility
predicate was corrected to the browser's `checkVisibility()`; the four affected
checks were rerun successfully, with only the three jobs baselines updated.
No external employer submission or live paid model call was used for this slice.

#12 is the next issue; its country parser work is tracked separately and is not
claimed complete by these salary changes.

## Continuation: #12 — residence eligibility and observed source coverage

Residence eligibility now uses a typed `RemoteEligibilityEvidence` result:
ELIGIBLE, INELIGIBLE, UNKNOWN or CONFLICT. It records candidate country, explicit
country sets, scope, separate authorization text, exact excerpts, URL, source,
observation time, posting hash and geographic vocabulary version. The existing
geographic display remains a compatibility projection of this result.

| Requirement                                  | Implementation                                                                      | Evidence                                                                                                                                                   |
| -------------------------------------------- | ----------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Explicit scope and conflicting restrictions  | `domain/job/remote_eligibility.py`, compatibility `evidence.py`                     | E01–E10 dataset; Germany/US/Japan, Unicode punctuation, explicit exceptions, negated hiring, instruction/question and citizenship cases                    |
| Candidate-specific evidence and invalidation | `application/job/eligibility.py`, owned refresh/SQL stores                          | SQL policy/paging test changes country, posting text and evidence age; stale or changed evidence becomes UNKNOWN                                           |
| Policy before expensive scoring              | Existing discovery pipeline; saved country/policy in SearchPreferences              | Fake source/scorer tests prove excluded/strict-unknown listings never reach scoring; rejected geography remains persisted for inspection                   |
| Fail-closed execution under saved policy     | Existing preparation/submission policy reads current preferences and fresh evidence | SQL guard blocks unknown residence; fit score is not an input. Unsupported autonomous submission remains disabled by the P0 gate                           |
| Observed source health                       | SearchRun source-health JSON, `/jobs/source-health`, search receipt coverage        | SQL 429 test preserves previous successful fetch timestamp and all saved results; checked/failed/duplicate/verified-scope counts persist                   |
| Browser evidence and country controls        | Global jobs filters, source/excerpt details and workspace evidence panel            | Seven real API/SQL acceptance tests passed; residence test switches Egypt/Germany, strict/review, reload, source links and axe/screenshots at 375/834/1440 |
| Shared salary semantics                      | #32 implementation above                                                            | Original currency/cadence and unknown FX retained                                                                                                          |

Backend validation: **4,434 passed, 23 skipped, 8 expected failures** across unit,
contract, CI and PostgreSQL/Redis integration tests. Frontend: **631 unit tests
passed**, typecheck, ESLint and production build passed. All seven real API/SQL
acceptance checks passed. The full mocked browser comparison is also run against
committed baselines; no CI snapshot-update behavior was changed.

Apply migration `0025_source_observations` before deployment. It adds a JSONB
observation column to search runs; no existing candidate data is rewritten.

Geographic vocabulary is versioned `residence-groups-2026-10-27-v1`.
[EU membership](https://european-union.europa.eu/principles-countries-history/eu-countries_en)
and [UN M49 Europe/Africa](https://unstats.un.org/unsd/methodology/m49/overview)
were checked against primary sources. Middle East is an explicit product grouping
including Egypt, as required by E03; it is not a universal employer payroll
footprint. English scope aliases and explicit ISO codes are deterministic;
unrecognized names, ambiguous/unsupported language and missing employer evidence
remain unknown. Live verification expires after 24 hours. Inspecting a fresh
result can reuse the source check; an explicit refresh or submission refresh
still asks the source again.

The E01-E10 residence corpus is registered with the strict offline evaluation
contract and uses its standard acceptable/forbidden outcome schema. All ten
classifications and negative classification checks run in the offline quality
gate; the dataset is neither ignored nor exempted from validation.

## Continuation: #29 — persisted actionable work

The permanent generic Agent status indicator is removed on desktop and mobile.
A quiet header shows a count only when current durable state requires candidate
action; its link names a concrete owned application. SSE history and reconnect
state never become global execution status.

| Requirement                                | Implementation                                                                                                                                   | Evidence                                                                                                                                                           |
| ------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Typed actionable state                     | `domain/work.py`, injected `application/work/items.py`                                                                                           | 15 pure cases cover the five action kinds, routine states, stable identity and resolution                                                                          |
| Current durable projection and real counts | One owned SQL snapshot of applications, unanswered fields, latest browser checkpoint and workflow identity; `GET /work-items?status=open&cursor` | Real SQL API test covers six interventions, paging, deduplication, count, manual-answer resolution, legacy stale flags and cross-account cursor/deep-link refusals |
| Real pause reason                          | Execution checkpoints and SQL browser sessions retain `intervention_reason`                                                                      | All 15 fake-employer interruption browser tests pass, including explicit OTP checkpoint reason assertions                                                          |
| Event behavior                             | Header event subscription only invalidates the query for relevant application events; writes invalidate it too                                   | UI tests replay 100 routine events and three duplicate interventions; transport reconnect produces no status, one durable subject produces one action              |
| Concrete answer deep link                  | Work-item URL opens the exact persisted field in review; successful PATCH clears its flag                                                        | Real API/SQL browser flow saves the answer and verifies the intervention disappears after reload; no employer call                                                 |
| Restart-safe review                        | Reconstructed plans use compatible conservative origin labels; unavailable CV/model evidence is not invented                                     | Browser regression exposed and fixed an UNKNOWN-origin crash; existing review tests pass                                                                           |
| Mobile, keyboard and accessibility         | Real work-item browser flow scans axe and captures 375/834/1440 viewport images                                                                  | Header and work queue contain no overlapping content; generic Agent assertions replaced with quiet-header checks                                                   |

Validation: **4,450 backend tests passed**, 23 skipped and 8 expected
failures; **634 frontend tests passed**; all **8 real API/SQL acceptance tests
passed**; Ruff, ESLint, mypy, typecheck and production build passed. Sixteen focused
SQL/interruption checks also passed after adding legacy-answer and pause metadata
assertions. The global snapshot pass is one query and exact over the owned
application set; it has no arbitrary scan cap. It can become an indexed durable
projection if application volumes warrant it.

The 33 page baselines were intentionally regenerated for the header change. A
local updater accidentally included the deliberate-drift negative test; the
normal dashboard baseline was regenerated, visually inspected, and the updater
was rerun with only `visual baselines` selected. All 33 normal page comparisons passed in the broader browser run; the negative
drift guard also passed. A precondition now rejects updater mode before that
negative test can touch a baseline. CI still never updates baselines.

The broader run passed 141 browser checks and failed three profile fixtures that
returned `{}` for the newly added endpoint. Those fixtures now return its real
empty contract. The client also rejects malformed work data without crashing the
shell. The three profile journeys and the drift guard then passed together: 144
unique browser checks verified, with three existing deprecated skips. Production
startup/no-MSW checks: four passed. Seventeen focused work-item/cursor checks
passed after the final validation refinements.

This projection currently covers application-associated work. Standalone
campaign/discovery failure actions await the durable-run followthrough in #23;
SSE does not synthesize those missing persisted subjects. #29 remains open for
that remaining scope.

The following sections track #22 (effective provider capabilities). No issue is closed or
published merely because a local implementation exists.

## #22: enforce Search revocation and distinguish diagnostic readiness

The candidate's Search connection now gates REST discovery, assistant discovery,
scheduled discovery, worker enrichment, and owned listing refresh. Provider handles
re-read the candidate's saved setting in a fresh transaction before each query,
retry, or detail fetch. A queued handle cannot preserve an earlier permission;
other candidates retain their own deployment-authorized access. Replaying a
completed run still returns its recorded result without contacting a provider.
Chat tools now use fresh transaction factories rather than nesting capability
checks inside a reused request session.

An empty/unconfigured source deployment returns an actionable
`CONFIGURATION_REQUIRED` response before creating a search task. Disabling Search
returns `USER_DISABLED`. Connections reports configured providers, authorization,
health, diagnostic provenance, and operational verification separately. A generated
PDF or local browser page proves basic health only, with no verified workflow
scopes. Unsupported services cannot appear connected. Arbitrary stored provider
metadata is excluded from the response. The UI removes the unconditional claims
that MCP adapters are active and credentials/workflows are verified. Its mobile
compatibility table is keyboard accessible.

| Requirement | Verification |
| --- | --- |
| Candidate isolation and revocation across REST/chat/worker | `tests/integration/test_effective_capabilities.py::test_disable_search_blocks_all_entry_points` uses PostgreSQL and two counted sources |
| Queued handles and detail fetches cannot bypass revocation | `tests/unit/interfaces/test_effective_search_capabilities.py::test_revocation_blocks_queued_source_calls_and_preserves_other_candidate` |
| Enabling an unconfigured source explains setup | `tests/unit/interfaces/test_connections_router.py::test_enable_unconfigured_search_returns_setup_required` |
| Basic parser health grants no workflow | `tests/unit/interfaces/test_connections_router.py::test_basic_parser_probe_does_not_verify_workflow` |
| Reload, disable/enable, real source call counts, parser status and inaccessible voice | `frontend/e2e-acceptance/connections-effective.spec.ts`, real API/SQL with local injected providers; screenshots and axe at 375/834/1440px |
| Empty source registries never claim successful discovery | `tests/integration/test_composition.py::test_a_search_with_no_sources_requires_setup` |

No migration or new dependency is required. Existing connection rows hold the
preferences and bounded probe provenance. Rollback is the code commit; there are
no new provider credentials to migrate. The dedicated 0008 migration regression
now upgrades to its own revision rather than replaying later migrations onto a
schema created from current models. The idempotency search fixture explicitly
installs its local source instead of relying on an empty deployment to start.

This is the Search enforcement slice of #22 and the empty-deployment blocker from
#26. #22 remains open; the next section adds Browser/model/CV execution enforcement.
Functional workflow probes and provider factory/catalog work remain pending. Existing P0
submission gates remain authoritative; passing these diagnostics grants no
submission authorization. #26 still needs provider-level configuration and
onboarding.

Search-only checkpoint validation (`1944069`): the complete backend unit/contract/CI/integration run
passed **4,475 tests** (four skips, eight expected failures), including real SQL,
container migration and Redis worker recovery. Frontend **635 tests** passed;
ESLint, TypeScript, production build/bundle budget, Ruff formatting/lint, mypy
(374 source files) and all three import contracts passed. The complete real
API/SQL browser acceptance suite passed **nine tests**, including the new
Connections journey and three viewport accessibility checks. Test logs are in
`/tmp/rest-capability-*`; normal CI should reproduce these checks.

The regular browser run verified **144 unique checks**: 143 passed in the full
run; one browser-close disk-write failure passed on its targeted rerun. Three
existing deprecated-flow skips remain. The final Connections screenshot rerun
also passed after releasing temporary browser files and clearing the generated
mypy cache. Screenshots were inspected. Both reruns used normal assertion mode;
no visual baseline was regenerated. `E2E_UI_PORT` and `E2E_MOCK_UI_PORT` now permit
isolated UI ports when another local stack occupies the defaults.

## #22: Browser, model and CV parser revocation

Browser execution now rechecks the candidate's persisted connection and live
stop policy before launching, planning a browser step, navigating, filling a
field, uploading a resume, and continuing an OTP step. API and queued worker
engines receive the same authorization callback and fresh transaction factory.
A revocation after the first field prevents the next mutation. A revocation
after launch closes the newly opened, not-yet-registered session. Cleanup remains
available when execution has been revoked.

Submission rechecks Browser permission in the saved-policy gate and again after
the final-preview grant is claimed, immediately before returning to the submit
click. A previously completed submission still replays its durable receipt;
revocation does not erase or re-submit it.

The model spending ledger now applies the same candidate connection decision
before admitting a completion, schema fallback, or embedding reservation. It
commits a `DENIED` entry with `USER_DISABLED`, dispatches no provider request,
and preserves prior completed charges. Another candidate's model access is
unchanged. This is additional admission control; existing price validation,
spending caps, unknown-charge holds, and idempotency remain in force.

CV upload and replacement check parser permission immediately before parsing.
Denied operations never parse the document or write its replacement bytes. The
check lives in the shared application use cases used by the API rather than in
a UI-only toggle. Reading an existing owned document remains available.

| Requirement | Verification |
| --- | --- |
| Disabled Browser opens nothing | `tests/unit/application/application/test_browser_capability.py::test_disabled_browser_blocks_launch_before_navigation` and `tests/integration/test_applications_api.py::test_browser_revocation_blocks_new_launch` |
| Mid-run revocation prevents the next field mutation | `test_browser_capability.py::test_revocation_between_fields_blocks_the_next_mutation` |
| Session cleanup after launch/revocation | `test_browser_capability.py::test_revocation_after_launch_closes_unregistered_session` |
| Already composed worker uses fresh permission | `tests/integration/test_effective_capabilities.py::test_queued_worker_engine_observes_browser_revocation` |
| Approval cannot bypass revocation | `tests/integration/test_applications_api.py::test_browser_revocation_after_approval_blocks_submit_click` |
| Existing confirmed outcome survives revocation | `tests/integration/test_applications_api.py::test_completed_submission_remains_auditable_after_browser_revocation` |
| Completion/embedding denial is durable and candidate-scoped | `tests/integration/test_llm_budget_ledger.py::test_model_revocation_blocks_completion_and_embedding_and_records_denial` |
| Upload and replacement do not parse/store after disable | `tests/unit/application/candidate/test_parser_capability.py::test_disabled_parser_denies_before_parse_or_storage` (both commands) |
| UI toggle and reload block real actions | `frontend/e2e-acceptance/connections-effective.spec.ts`, Browser/parser journey, real API/SQL and unchanged local fake-ATS events/resume rows |

No migration or dependency is required. Existing connection preferences and
budget denial records provide the persisted state. Rollback is this code commit;
no credentials or live employer data were added. Unsupported Email/Voice services
remain unavailable. Functional diagnostics, provider factories/catalog and
provider-level source controls remain open in #22/#26; basic diagnostics still do
not attest to a live employer workflow.

Validation for Browser/model/parser enforcement: **4,466 backend tests passed**,
with 23 skips and eight expected failures in the complete unit/contract/CI/
integration run. The focused service API/ledger run passed 150 tests, queued
worker/revocation checks passed five, and **40 real Chromium/fake-ATS tests**
passed. The complete API/SQL acceptance suite passed **ten tests**. Frontend
ESLint/TypeScript, Ruff lint/formatting (720 files), mypy (375 source files), and
all three import contracts passed. Logs: `/tmp/rest-service-revocation-*` and
`/tmp/rest-browser-revocation-*`. Model transports were injected fakes; no live
applications or paid model calls were made by these checks.


## #22 continuation: selected-CV functional diagnostics

The basic generated-PDF check remains health-only. Connections now offers an explicit selected-CV test using the same injected parser and encrypted storage as uploads. It reparses the owned original bytes, checks their SHA-256 against the stored document and corroborates up to eight user-supplied text fields. Foreign/missing documents return the same 404; a disabled parser makes no storage calls. SQL revocation during parsing cannot restore enablement or publish stale success.

Only probe type, scope, provider, observation time and provenance enter the connection record; CV text and supplied field values are not persisted there or sent to a model. A successful selected-document test grants no ATS permissions and does not certify arbitrary CVs. The UI exposes success/degraded results and retained provenance. The acceptance fixture now uses a valid public 32-byte encryption key so the real storage boundary is exercised.

Verification: six new parser API regression tests plus eight existing Connections tests pass; one real-SQL in-flight revocation test passes; all eleven real API/SQL Chromium acceptance journeys pass, with success/degraded screenshots at desktop/tablet/phone sizes and zero accessibility violations. Backend unit/contract suite: 3,843 passed, 4 skipped, 8 expected failures. Frontend: 635 tests passed; lint, types, build, Ruff, mypy and all three architecture contracts pass.

This completes the selected-CV diagnostic slice only. Issue #22 remains open for provider-factory integration, provider-level scope controls, browser functional diagnostics and the remaining cross-entry-point acceptance matrix. No database migration or new dependency is introduced; rollback restores the previous Connections UI and removes the functional-test endpoint.


## #22 continuation: local browser functional diagnostic

The Browser card now separates the blank-page health check from an explicit fixture-form test. The functional adapter uses the production browser manager and generic ATS inspector/filler with synthetic values in an isolated temporary profile; every network request is aborted and no submit action is invoked. It verifies field readback, submission-attempt count and request count. Authorization is rechecked before launching, at fill boundaries and before recording results. The UI labels successful fixture observations as a Test provider and grants no live ATS scope. Failed or contradictory measurements remain degraded; an exception records no invented zero counts or provider exception text.

Verification: 22 Connections API tests pass, including ownership, revocation, measurement consistency and error redaction. Three native Chromium diagnostic tests and the SQL in-flight parser-revocation test pass. All 12 real API/SQL Chromium acceptance journeys pass, including a deliberately broken form fixture, retained degraded state and responsive screenshots with zero axe violations. Backend unit/contract suite: 3,851 passed, 4 skipped, 8 expected failures. Frontend lint, types, all 635 tests and production build pass. Ruff and mypy pass. The provider factory and provider-level scope work in #22 remains open; neither diagnostic grants production submission authority.
