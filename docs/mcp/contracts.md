# MCP server contracts

Operator and client setup: [integrations.md](integrations.md).

## Protocol and compatibility

The inbound server uses the official **Python MCP SDK 1.30.0** and its low-level `Server`. Retain the patched 1.x API; upgrading the existing outbound MCP integration or adopting a new protocol revision requires its own compatibility check. Resources, prompts, sampling, elicitation and experimental protocol tasks are not required. Durable operations are ordinary tools, independent of transport sessions.

| Client                | Runtime tested locally        | Transport                           | Protocol                                       | Observed checks                                                                                                    |
| --------------------- | ----------------------------- | ----------------------------------- | ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| Python SDK 1.30.0     | Python 3.12.12                | stdio                               | 2024-11-05, 2025-03-26, 2025-06-18, 2025-11-25 | initialize, authorized catalog, bounded owned reads                                                                |
| TypeScript SDK 1.32.2 | Node 26.11.1; CI uses Node 22 | stdio                               | 2025-11-25                                     | independent subprocess, owned/foreign reads                                                                        |
| Python SDK 1.30.0     | Python 3.12.12                | stdio and stateless Streamable HTTP | 2025-11-25                                     | reconnecting search → inspect → real PDF tailoring → prepare → review                                              |
| TypeScript SDK 1.32.2 | Node 26.11.1; CI uses Node 22 | stdio and stateless Streamable HTTP | 2025-11-25                                     | same tool-only workflow, independent implementation                                                                |
| TypeScript SDK 1.32.2 | Node 26.11.1; CI uses Node 22 | HTTP + local OIDC issuer fixture    | 2025-11-25                                     | protected-resource/authorization discovery, authorization code, S256 PKCE, resource indicator, signed access token |

No assistant product or live identity-provider deployment is certified by these fixtures. Any MCP client can use the standard stdio contract; hosted clients also need OAuth support compatible with the configured provider. Client registration, consent and refresh behavior belong to that provider. Hosted tokens currently require signed RS256/ES256 JWT access tokens with `sub`, `client_id` (or `azp`), resource `aud`, `iss`, `iat`, `exp` and a space-delimited `scope`. Opaque access tokens and vendor-specific claim layouts are not accepted.

## Catalog and authority

Every tool schema rejects unknown fields and caller-supplied candidate identity. Discovery filters by granted scopes; every call validates again. Annotations describe behavior and never grant permissions. No approval, submission, arbitrary URL execution, arbitrary browser command or administrative tool exists.

| Scope                  | Tools                                                                | Behavior                                                                                                  |
| ---------------------- | -------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| none                   | `get_capabilities`                                                   | visible catalog and granted scopes                                                                        |
| `jobs:read`            | `list_jobs`, `get_job`, `get_fit_task`                               | owned shared reads, bounded untrusted description, and a batch of unjudged postings for the host to judge |
| `profile:read`         | `get_profile`, `get_search_preferences`                              | approved evidenced fact IDs/categories and search preferences; no CV/contact text                         |
| `applications:read`    | `list_applications`, `inspect_application`, `get_application_review` | owned status, current document/answer references and configured review URL                                |
| `campaigns:read`       | `list_campaigns`, `inspect_campaign`                                 | paged summaries or one saved criteria snapshot                                                            |
| `operations:read`      | `get_operation`                                                      | owned durable state and saved result                                                                      |
| `operations:cancel`    | `cancel_operation`                                                   | cooperative cancellation with separate requested/stopped facts                                            |
| `discovery:write`      | `search_jobs`, `verify_job`, `submit_fit`                            | durable bounded source work; saved exclusions and source authorization apply; host fit verdicts stored    |
| `campaigns:write`      | `create_campaign`                                                    | durable saved snapshot; no submission authority                                                           |
| `resumes:write`        | `rate_resume`, `tailor_resume`                                       | owned identifiers, evidence validation, model budget and versioned artifacts                              |
| `applications:prepare` | `prepare_application`                                                | a new PREPARE_ONLY record and human review handoff; no employer browser                                   |
| `browser:write`        | `fill_application`, `pause_application`, `resume_application`        | optional existing API-owned FILL_ONLY session; human UI handles credentials, missing answers and recovery |

Network/cost-bearing commands require a bounded `idempotency_key`. Search criteria arrays, query text and IDs have explicit schema limits. Job/application/profile lists accept 1–50 items; campaign summaries accept 1–20. Cursors bind the candidate and query/filter context. Campaign ordering uses stable IDs, independently of the web UI's latest-50 list.

## Recommended jobs without a model key

Recommendations are a judgement, and a judgement needs somebody to make it. With no model configured the judgement is the host agent's, and it is made on request rather than in the background: the dashboard's **Start scan** button records the request, and `/recommend` is the host agent answering it. Both go through the same two tools, so a host agent that defines `/recommend` only has to call them in order.

1. `get_fit_task` (`jobs:read`) returns the candidate's own stated roles, technologies and locations, plus a batch of postings they have not acted on, dismissed or had judged yet, with the rules. Posting text is untrusted data.
2. `submit_fit` (`discovery:write`) takes one verdict per posting: a score from 0 to 100, short factual strengths and gaps. The server refuses a score outside that range, a posting that is not the candidate's, and a posting already acted on.

Stored verdicts are the same `job_matches` rows the model path writes, marked `evaluated_by: host_agent`, so the ranking and the dashboard read them unchanged. The dashboard labels them as the host agent's own judgement out of 100, never as a model fit percentage, because no model ran. An empty list is never left bare: it says whether a scan is waiting, how many postings an answered scan actually judged, or that nothing has been asked yet.

## Result contract

```json
{
    "schema_version": "1.0",
    "status": "accepted",
    "data": { "operation_id": "opaque-owned-id", "state": "queued" },
    "operation_id": "opaque-owned-id",
    "warnings": [],
    "error": null
}
```

`status` is `succeeded`, `accepted` or `failed`; operation state is separate. SDK responses include identical JSON in structured content and text. `isError` is true only for failed tool calls. Stable error codes cover invalid arguments, not found, forbidden, policy blocked, unavailable, user action, conflict and uncertain outcomes. Provider exceptions are not returned. Error correlation IDs contain no credential or provider payload.

Results are bounded to **128 KiB encoded UTF-8**. Oversized responses fail safely rather than silently dropping facts. The local API client streams at most 1 MiB, accepts only catalog tool paths, refuses redirects, and accepts only HTTPS or loopback HTTP backend origins without embedded credentials/query/fragment. Profile SQL selects approved fact references without selecting free text. Posting content is size-capped and marked untrusted; it never changes grants or authorizes tools. LinkedIn remains a manual handoff; no session-cookie scraping was added.

## Durable execution

Migrations 0026–0027 store operation identity, immutable command snapshots, key reservations and worker leases. One PostgreSQL transaction accepts principal/tool/key/input-hash identity and queued work. Twenty duplicate starts retain one identity. Internal authority snapshots are excluded from the client payload hash, so token refresh does not break replay; replay retains the original accepted authority.

Celery's opt-in discovery queue polls search, verification, campaign, resume and preparation commands. `SKIP LOCKED` claims prevent concurrent delivery. There are at most ten queued/running operations per candidate; replays and polling remain available at capacity. Stable search run keys, artifact/application IDs and checkpoints preserve prior effects. A worker lease is 600 seconds and handler budget is 540 seconds. Expired running work becomes `uncertain`, never automatically replayed. Uncertain and active identities never expire into a second attempt. Confirmed terminal keys can renew after 24 hours while prior results remain readable.

Operation states: `queued`, `running`, `needs_user_action`, `ready_for_review`, `succeeded`, `failed`, `cancelled`, `uncertain`. Revision compare-and-set fences stale writers and cancellation races. Safe completed-effect receipts are persisted before the next cancellation/authority check, including when a cancellation writer changes the revision. Repeated receipt contention becomes uncertain for reconciliation. A completed effect is retained on cancellation. Queued work stops immediately; running work reports cancellation requested until its owner acknowledges. Prepare-only review cancellation retains the application and saved artifacts. Provider outcome ambiguity requires reconciliation, not a generic retry.

Search results flag `already_seen` from saved history and `already_applied` only from a confirmed submission receipt. Evidence unavailable or unknown stays unknown. Resume rating returns coverage and requirement references, not CV quotations. Tailoring validates against source evidence, renders a new version, preserves the original, and returns an owned artifact reference. Review rechecks current ownership and document existence. Prepare-only questions are explicitly uninspected; persisted answer text alone does not establish grounding.

## Hosted security and lifecycle

Migrations 0028–0029 store explicit account/client grants and atomic per-candidate request windows. Tokens are checked against the configured issuer's OIDC discovery and JWKS, exact resource audience, expiry and fixed asymmetric algorithms. Discovery/JWKS fetches have time/size limits, no redirects or environment proxies, and a 60-second cache. JWKS must share the configured issuer origin. Rotation with an unknown key may require up to 60 seconds; metadata endpoints must expose overlapping keys during rotation.

Hosted startup refuses the tokenless local-development account; existing account authentication or an enforced local account API token is required. The authenticated account explicitly links a proven token's issuer/subject/client identity. Another account cannot take that link. Effective scopes intersect token, persisted grant and deployment scopes. Each HTTP request and worker/provider boundary rechecks relevant authority. Accepted work stores grant ID, scope/expiry references and resource, never the bearer token. Expired/revoked authority refuses further effects. Upstream provider credentials, local API tokens and hosted OAuth tokens are separate; no token passthrough occurs.

The official SDK stateless HTTP manager runs at `/mcp` in the existing API lifespan with a 256 KiB request limit, exact configured Host/Origin allowlists, auth challenges and graceful shutdown. Request quotas default to 120/minute per candidate and are shared across API replicas. A disabled endpoint returns 404. HTTP session state conveys no operation ownership.

Browser commands are consumed only in the API, never by Celery. They share the existing run registry, per-application guard, SQL execution lease, stop policy, planner and fill engine with the web UI. They require a previously opened FILL_ONLY run; PREPARE_ONLY and REVIEW_AND_SUBMIT are refused. Filling always uses dry-run semantics. Login/MFA/CAPTCHA and missing answers hand off to the owned web UI. Resume uses the held signed pause; no token, credential, answer or OTP is accepted as an MCP argument. Missing/restarted ownership requires explicit recovery. Cancellation is bound to the held browser session and reports stopped after confirmed closure.

Migration 0030 appends safe operation receipts in the same transaction as state changes. Receipts contain operation/candidate identifiers, bounded tool, state/event and time; they omit payloads. Metrics use catalog tool/state labels only: outcomes, handler duration and queue wait. No candidate, subject, client, URL or job ID is a metric label. Independent switches and drain/reconciliation procedures are in the runbook.

## Upstream design review

Official SDK examples were studied as design references; no upstream implementation was copied. Python SDK v1.30.0 uses MIT; the pinned TypeScript SDK 1.32.2 package uses MIT. Both public repositories exceed the requested 1,000-star threshold at inspection. Licensing must be rechecked before copying source or upgrading packages.

- [Python SDK authentication/resource-server example](https://github.com/modelcontextprotocol/python-sdk/tree/v1.30.0/examples/servers/simple-auth): separate authorization server and resource server, resource audience and scopes. Our adapter additionally requires explicit revocable candidate/client grants and bounded metadata fetching.
- [Python SDK stateless HTTP example](https://github.com/modelcontextprotocol/python-sdk/blob/v1.30.0/examples/servers/simple-streamablehttp-stateless/mcp_simple_streamablehttp_stateless/server.py): manager lifespan and JSON responses. Our transport additionally applies linked identity, feature gates, quotas and shared service dispatch.
- [Python SDK pagination example](https://github.com/modelcontextprotocol/python-sdk/tree/v1.30.0/examples/servers/simple-pagination): protocol catalog pagination differs from candidate-scoped application data cursors.
- [MCP authorization specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization), [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728), [PyJWT validation API](https://pyjwt.readthedocs.io/en/stable/api.html): protected resource discovery and resource-bound signature/claim verification.
