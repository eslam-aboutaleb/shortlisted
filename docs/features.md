# Features

What each part of the system does, and what it deliberately will not do. Every
statement here is enforced somewhere in code; the pointers in
[architecture.md](architecture.md#where-the-safety-lives) say where.

## Onboarding wizard

An eight-step guided flow — CV upload, target roles, locations & remote type,
salary expectations, per-cycle application caps, excluded companies, advanced
filters, and a review screen that shows the whole draft before anything runs.
Step state lives in the URL, so a reload mid-wizard restores the step you were
on, and the draft itself is persisted to `sessionStorage` on every change. Each
step validates before you advance, with errors tied to their controls through
`aria-describedby`/`aria-invalid` and announced via `role="alert"`.

## CV intake

Drag-and-drop or browse upload with real progress (`XMLHttpRequest`, since
`fetch` exposes no upload-progress event), then server-side parsing with status
polling. The extracted profile is shown for review and is editable per section;
edits update the draft immediately and are pushed to the profile API.

## Search assistant

Describe roles, locations, seniority, and skills in a conversation. The
assistant uses verified CV facts to propose search preferences in interactive
cards; you can edit and save those preferences, then start discovery as a
separate action. Application answers use CV evidence or your explicit answers
and stop at your review before submission.

## Recommended jobs (host-judged scan)

The dashboard has a **Start scan** button that asks your agent for a judgement
on a batch of discovered postings. The scan is explicit: nothing runs in the
background on your behalf, and the dashboard says "waiting for the host agent"
until the agent answers.

- The batch is the postings that have no verdict yet, oldest discovery first.
- The agent pulls it with `get_fit_task` and returns verdicts with `submit_fit`.
- A score must be an integer 0–100, and a verdict for a posting that is not the
  candidate's is refused outright. No score is ever invented: a job without a
  verdict stays without one.
- The card says `62/100, host-judged`, not a percentage fit, so the number is
  attributed to whoever produced it.
- When a model is configured, its scores are used instead; the empty states
  distinguish "no scan yet", "waiting for the agent" and "nothing left to
  judge".

## Salary intelligence

Free-text salary parsing across currencies and cadences: `$90k–$120k`,
`£45,000 per annum`, `EGP 25,000 monthly`, `₹12 LPA` (lakh/crore), European
decimals (`60.500,00`), and more. Figures are annualized and normalized to a
monthly view using documented working-time assumptions. Bonus and equity are
recorded beside the base, never inside it.

The never-a-wrong-guess rule means ambiguous or malformed input yields `None`
plus an explanatory warning — never a fabricated figure that would silently
break the salary-floor filter. A cross-currency floor is compared through an
injected rate provider that records its own source and timestamp; a pair nothing
can quote stays `SALARY_UNKNOWN` rather than being converted at a rate this
repository made up.

## Deduplication

The same job posted by three sources collapses to one fingerprint: the company
name is normalized (suffixes such as `Inc`/`Ltd`/`GmbH` stripped, alias registry
applied), the title is case-folded to alphanumerics, and the URL is
canonicalized (tracking parameters dropped, query sorted, host/scheme
lower-cased, fragment and trailing slashes removed). A posted-at fallback
buckets the day, so a repost hours later still matches.

## Monitored discovery

Start a one-off search from the dashboard, or leave the worker and Celery Beat
running for recurring searches. The default cadence is every 30 minutes and can
be changed with `APP_QUEUE__DISCOVERY_CRON`. Job search is opt-in: set
`APP_DISCOVERY__WEB_SEARCH_ENABLED=true` and provide a SerpAPI key in
`APP_DISCOVERY__SERPAPI_API_KEY`. The key travels in a header, never in a URL;
one query pulls at most `APP_DISCOVERY__SERPAPI_MAX_PAGES` pages (5 by default,
because each page is a billed request), a 429 is retried as a transient
throttle, and no link a provider hands back is ever fetched.

A source that fails transiently is retried within a bounded budget and then
skipped and recorded: one unavailable source never fails the cycle. The API and
worker build the same configured source, and the readiness probe reports which
capabilities — sources, fit scoring, exchange rates — are not configured rather
than claiming coverage it cannot provide.

Docker Compose starts one Celery Beat scheduler with the worker, and `make dev`
starts the same pair locally. Run only one scheduler per deployment; multiple
schedulers can enqueue the same scheduled tick.

## Sources

Free, keyless boards are on by default: Remotive, Arbeitnow, Remote OK,
Himalayas, We Work Remotely, and the experimental Wuzzuf and Bayt. Direct ATS
feeds (Greenhouse, Lever, Ashby, Workday) are read from the board a posting
points at. USAJOBS and Adzuna need their own keys. SerpAPI-backed web search is
the paid option, off by default.

### LinkedIn

LinkedIn Easy Apply is a manual handoff: LinkedIn prohibits third-party browser
automation, so the app opens the posting for the candidate and blocks browser
automation on LinkedIn domains, including redirects.

One narrow exception exists, and it turns on the moment you supply your own
LinkedIn credentials (`APP_SOURCES__LINKEDIN__EMAIL` /
`APP_SOURCES__LINKEDIN__PASSWORD`): an automated LinkedIn *search* source that
signs in and runs directly. Supplying credentials is the explicit opt-in, and it
is your decision with your account: it violates LinkedIn's User Agreement, the
private API it reads can change without notice, and the signed-in account can be
restricted or banned — use a separate account, never your primary one.

The source is deliberately slow (one search at most every 30 minutes), stops
calling LinkedIn entirely on a 403/429 and never retries one, never retries
credentials LinkedIn rejected until they change, hands checkpoints and 2FA to a
manual headed-browser sign-in (`POST /api/sources/linkedin/session`), and
validates every response against externalised templates before trusting it. The
opt-in widens *search* alone: applying through LinkedIn stays manual, and the
egress block on LinkedIn hosts still holds for every application run.

## Embeddings

A LiteLLM-backed provider resolves the embedding model from the `embeddings`
settings role, embeds texts in one batched call, and caches by sha256 content
hash in a bounded LRU (so a rebuild re-embeds nothing unchanged and a
long-lived process cannot grow the cache without limit). A deterministic fake
provider backs the tests.

## Submission modes

`APP_APPLICATIONS__DEFAULT_MODE` is one of:

| Mode | Behaviour |
| --- | --- |
| `PREPARE_ONLY` (default) | prepares to `READY_FOR_REVIEW` and stops |
| `REVIEW_AND_SUBMIT` | a human confirms a preview token before submit |
| `AUTOPILOT` | submits through your standing opt-in instead of a per-application click |

Autopilot needs `APP_AUTOPILOT__ENABLED=true` or it refuses. `APP_AUTOPILOT__DRY_RUN`
defaults to false, so an enabled autopilot submits; true is an opt-in trial
(fill, stop before the click, audit receipt). `APP_AUTOPILOT__DAILY_CAP`
(1-100) is optional; a kill switch halts every attempt and an append-only audit
log records each one. CAPTCHA, login and security codes are never bypassed.
Per-cycle caps (discover/shortlist/prepare/submit) bound what one discovery
cycle may do.

## Auto-fill to review

For a specific job, **Auto-fill to review** opens the application form, fills
grounded answers where possible, and stops at the review step. You inspect the
answers and explicitly approve each submission. The automatic assistance does
not send applications on its own.

The browser agent supports external application forms such as Greenhouse, Lever,
Ashby and Workday. It fills answers supported by the candidate's CV and pauses
for sign-in, MFA, CAPTCHA or unanswered questions. Unanswered questions can be
answered in the application UI and are then carried into the run as
candidate-provided values.

The planner can also reuse an exact answer the candidate previously edited for
the same employer; it labels that provenance, never sends the answer to the
language model, and excludes sensitive or context-dependent categories such as
salary, work authorization, sponsorship, relocation, and numeric answers.
Sign-in and account creation happen in the visible browser; passwords are not
read from profile fields or sent to the language model.

## Confirmation and the uncertain edge

When the browser cannot verify a vendor's confirmation, the application is left
`SUBMISSION_UNCERTAIN` rather than called either way. Two edges lead out of it
and neither is taken on the system's own initiative:

- `confirm-submission` records that it went out on your own word, with the
  artefact the confirmation showed you.
- `retry` returns the application to a fresh review cycle.

A retry never goes straight back to submitting, preserves the attempt count and
every answer already typed, and never closes a browser that is still running.

## Idempotency

A submission is identified by the `Idempotency-Key` header it carries: the
commit decides before the browser is released, a replayed key answers the
recorded result instead of clicking a second form, and a second submit that
arrives while the first is still clicking is refused. Without the header a
submission is refused outright, because nothing could then answer a replay of
it.

## Accounts (optional)

The default `local_single_user` mode is one local candidate with no login: the
API answers on loopback and an optional shared token (`X-API-Token`) gates it.
Setting `APP_AUTH__PROVIDER=accounts` switches to per-user sign-in — argon2id
passwords, opaque session tokens, one candidate profile per account,
registration of the first account always allowed and further registrations
behind `APP_AUTH__REGISTRATION_OPEN`. The SPA shows `/login` only when the API
says a credential is required, so a loopback install never sees a login screen.

Profile and career-fact corrections made during onboarding are written to the
API, and the review copy says plainly when a write was not persisted.
