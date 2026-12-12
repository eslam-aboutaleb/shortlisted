# Reliability contracts and reproducible checks

## 1. User-controlled worldwide eligibility

Search markets, residence and work authorization are separate. A person living
in Egypt may search the United States and keep a U.S. employer's worldwide
remote listing. Set `eligibility_country=EG`, choose the desired markets in
`locations`, and leave **Include worldwide remote jobs** enabled
(`include_worldwide_remote=true`). The option is saved in Settings and can be
supplied per MCP search or campaign. Disabling it excludes worldwide remote
listings; it never grants permission to override a posting's country exclusion.

An employer/HQ or source country label alone is not a residence restriction.
Verified worldwide hiring can pass even if the listing is labelled United States.
Explicit Egypt exclusions are rejected. Contradictory worldwide/U.S.-only
requirements need review. Required EST overlap is not a residence constraint.
U.S.-applicant-only authorization language does not become an authorization
requirement for every international applicant. Personal authorization is never
inferred from location, citizenship, a CV or the worldwide checkbox.

`STRICT_VERIFIED` retains only verified residence eligibility.
`ALLOW_UNKNOWN_FOR_REVIEW` keeps ambiguous cases for a person to review.
Global customers or a global product do not establish global hiring.

## 2. Search diagnostics

Search results include `diagnostics.outcome`: `matches_found`, `partial_results`,
`no_matches`, `all_excluded`, `source_failure` or `source_unavailable`.
They retain bounded source health and inspected exclusions through MCP target
loops. Timeouts have a separate classification. Counts spanning rounds describe
observations, not unique job totals. A partial search is not described as complete
coverage, and none of these counts is a personal fit score. The dashboard's search
receipt displays the explanation and exclusion reasons.

## 3. CV structure and rendering

Only recognized section labels become section headings. Names, short skill names,
contact details and ordinary role descriptions remain content. Rendering rejoins
wrapped prose/bullets while preserving paragraph boundaries, labels, dated roles,
contact rows and source word/numeric counts. The uploaded CV stays immutable.
The existing PDF extraction/ATS round-trip gate still runs after editing.

## 4. Task-sized tool catalogs

For local stdio set `JOB_AGENT_MCP_TOOL_GROUP=search` (or `cv`, `apply`, `review`).
`select_tool_group` switches the advertised schemas and sends the standard MCP
`tools/list_changed` notification. `all` remains the compatibility default when
the variable is absent. This is context control, never an authorization grant:
backend grants and provider checks apply to every call. Stateless hosted HTTP
keeps its existing complete catalog, avoiding shared mutable focus between users.

Fixed-catalog hosts can keep using `describe_focused_tool` to load one schema,
then `read_focused_tool` for reads or `call_focused_tool` for writes. The read
wrapper refuses write tools. Both preserve backend permissions and validation.

Catalog token numbers from the benchmark use JSON size divided by four. They
include descriptor overhead but not host system prompts or other connected tools;
they are estimates, not billed token counts.

## 5. Interrupted submissions

An interrupted `SUBMITTING` or `SUBMISSION_UNCERTAIN` record requires confirmation
reconciliation before another click. The submission controller refuses under
its guard; MCP refuses before rebuilding a browser. A fresh operation key cannot
bypass an unresolved attempt on the same owned job. Existing plans, answers,
operation checkpoints and browser ownership records remain the recovery source.
Confirmed duplicates still return their receipt without another click.

Application reads expose preparation, filled-but-not-submitted, confirmed
submission and reconciliation-required stages separately. An advisory progress
field does not authorize submission. CAPTCHA, login, OTP and unresolved facts
continue to require user action.

## 6. Acceptance benchmarks

Use the repository runtime:

```bash
make reliability-benchmark
# Disposable PostgreSQL/pgvector and Redis must already be available:
APP_TEST__DATABASE_URL=postgresql+asyncpg://jobagent:jobagent@127.0.0.1:5432/testdb \
APP_TEST__DATABASE_SYNC_URL=postgresql+psycopg://jobagent:jobagent@127.0.0.1:5432/testdb \
REDIS_TEST_PORT=6379 make reliability-benchmark-full
```

Results are written under `var/`: JSON, acceptance log and JUnit XML. The versioned
fixture is `tests/fixtures/reliability/journeys.json`. Checks cover country and
worldwide contradictions, global-customer false positives, varied CV text layouts,
word preservation, cached parse payload size, empty/failed search outcomes and
application stages. Full mode adds real SQL/MCP and local Chromium employer-form
journeys, including interruptions, duplicate submission checks and PDF editing.
Skipped optional client checks are recorded. No paid model call or real employer
submission is performed. Times are observed baselines, not universal latency SLOs.
