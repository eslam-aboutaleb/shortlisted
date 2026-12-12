# Model features through the local Codex login

The dashboard host bridge acknowledges actions. It does not itself provide the
model port used by search parsing, assistant conversations, profile extraction,
CV rating/tailoring, question classification, answer generation, truthfulness,
review and fit analysis. The `codex` gateway mode supplies that port locally.

```dotenv
APP_LLM__GATEWAY_MODE=codex
APP_LLM__CODEX_COMMAND=codex
APP_LLM__REQUEST_TIMEOUT_SECONDS=180
APP_LLM__CODEX_MAX_CONCURRENT=1
APP_LLM__EMBEDDING_MODE=local
APP_LLM__LOCAL_EMBEDDING_CACHE=/absolute/path/to/shortlisted/var/models
```

Install the plugin dependencies, log in with `codex login`, and restart both API
and worker. No separate model API key or per-purpose provider/model mappings are
required in Codex mode. `APP_LLM__CODEX_MODEL` optionally chooses a Codex model;
otherwise the CLI default is used. The existing LiteLLM/proxy modes remain
available for separately configured providers.

## Execution boundary

Each judgment uses an ephemeral Codex process in a temporary directory, with
user configuration, apps, plugins, shell, browser and computer-use tools disabled.
The sandbox is read-only. The process receives bounded prompt/schema data over
stdin, not CV text in command-line arguments. It returns a strict JSON envelope;
the plugin then validates the enclosed data against its original JSON Schema.
Only validated data reaches the existing evidence and workflow gates.

Codex is never asked to navigate employer pages or edit the filesystem as part
of a model judgment. The plugin owns those actions. Invalid JSON/schema results
are refused, and this gateway does not regenerate or switch providers. The
existing bounded reviewer/fit loops retain their own explicit application-level
regeneration policy. Timeouts and cancellation terminate the child process.
Input size, response size, runtime and concurrent calls are bounded.

Actual CLI input/output token counts are recorded. Codex account charges are not
returned by the CLI, so USD cost is recorded as unknown (`null`), not zero.
Subscription/account usage is governed by Codex; the API-provider dollar budget
ledger cannot quote these host calls. There is no claim that host calls are free
or that an application's API-dollar cap limits Codex subscription usage.

## Local retrieval

`local` embeddings use FastEmbed's CPU model without sending embedding inputs to
a model API or consuming host-agent tokens. The first use downloads model files;
later uses reuse the cache. Documents and queries have separate caches. The
native vector is zero-padded to the store's existing 1536 dimensions, preserving
cosine similarity; the model ID identifies that representation. Oversized vectors or non-finite output are refused. Existing vectors from
other models are not silently reused. See the [FastEmbed documentation](https://github.com/qdrant/fastembed).

## Search and edit semantics

`search_query@v2` keeps employer markets, stated residence and worldwide hiring
separate. For “US employers hiring worldwide; I live in Egypt,” the parse should
carry `locations=["US"]`, `eligibility_country="EG"`, `remote_scope="global"` and
`include_worldwide_remote=true`. These fields survive the dashboard's submit;
empty model fields leave saved preferences intact. Neither residence nor a
worldwide preference proves citizenship or work authorization.

`resume_tailoring@v2` distinguishes document content from the authenticated
candidate's edit preferences. Specific safe edits take precedence over unrelated
relevance edits. Truth, numeric, source-word and artifact checks remain mandatory.

## Verification coverage

The live verification used the actual uploaded CV, a saved job, the real Codex
login, real local semantic embeddings, real PDF rendering and a local Chromium
form. Real employer applications were not submitted. Regression tests also
exercise malformed model output, unavailable CLI, timeouts, process cleanup,
concurrency, oversized tasks, evidence rejection and protocol boundaries.
