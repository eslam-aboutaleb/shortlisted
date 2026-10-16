"""An external MCP job-search server, as a discovery source (opt-in).

Bridges discovery to a Model Context Protocol (MCP) job-search server the
operator runs, so its results flow through the same normalisation, dedup,
filters, liveness and scoring as every native board. This adapter is a
pure mapper — it posts one JSON-RPC ``tools/call`` to the server's
Streamable HTTP endpoint, reads the postings back and maps them onto
``RawJob`` — and it decides nothing about what the candidate sees.

Off by default, and never reached unless ``APP_SOURCES__MCP__ENABLED``
names an endpoint: reaching a third-party endpoint is the deployment's
explicit decision, not a convenience. The compliance allow-list names the
``mcp`` kind, so a deployment that never enables it has nothing to
approve.

Three properties the mapping keeps:

* **A missing endpoint is an unconfigured source, not an error.** The
  pipeline skips it exactly as it skips any other unconfigured board, so
  a deployment that points at a searcher it has not started yet never
  fails a cycle — the run simply records nothing from it.
* **The tool's answer is read tolerantly.** MCP servers describe their
  postings differently, so both the ``structuredContent`` and the
  ``content[].text`` (JSON) shapes are accepted, each possibly a list
  directly or under a ``jobs``/``results``/``items``/``data``/``postings``
  key. A posting the adapter cannot read is a refusal, never a guess.
* **A posting without a title or URL is dropped, not half-formed.** The
  native boards drop such an entry for the same reason: a candidate could
  not act on it, and emitting it would put a phantom row in the list.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import httpx

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery, RawJob

#: The keys a structured payload hides its posting list under. Ordered by
#: how commonly the servers use them; the first list-of-objects found wins.
_LIST_KEYS: tuple[str, ...] = ("jobs", "results", "items", "data", "postings", "openings")

#: How long one MCP call may take before it is a transient failure.
DEFAULT_TIMEOUT_SECONDS = 30.0


class MCPSource:
    """A job-search MCP server, wired as a ``JobSource``."""

    name = "mcp"

    def __init__(
        self,
        *,
        endpoint: str,
        tool_name: str = "search_jobs",
        search_arg: str = "query",
        api_key: str = "",
        client: httpx.AsyncClient | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._endpoint = endpoint.strip()
        self._tool_name = tool_name or "search_jobs"
        self._search_arg = search_arg or "query"
        self._api_key = api_key
        self._client = client
        self._owns_client = client is None
        self._timeout = timeout
        self._next_id = 0

    @property
    def requires_credentials(self) -> bool:
        """True when this searcher authenticates with a token.

        A credentialed endpoint is treated as metered, so the discovery
        overfetch widening never multiplies its request count — it may be
        billed per call, and the widening buys the filters nothing they
        would not have rejected anyway.
        """
        return bool(self._api_key)

    async def is_configured(self) -> bool:
        """True once an endpoint is named.

        The endpoint is not probed here: a server that is down answers
        *configured* and fails at query time as a transient error, which
        the pipeline's bounded retry then records as a skipped source.
        Probing on every cycle would spend a request just to ask.
        """
        return bool(self._endpoint)

    async def search(self, query: JobQuery) -> list[RawJob]:
        """Every posting the MCP tool returns for ``query``.

        One ``tools/call`` carries the search argument, the location and
        the limit; the tool's answer is read for its posting list and each
        entry is mapped. This adapter never narrows the result: filtering,
        dedup and scoring are the application layer's, exactly as for a
        native board.
        """
        payload = await self._call_tool(self._arguments(query))
        entries = _postings(payload)
        jobs: list[RawJob] = []
        for entry in entries:
            job = _raw_job(entry)
            if job is not None:
                jobs.append(job)
        return jobs

    async def get_job(self, job_url: str) -> RawJob:
        """One posting by URL, re-run through the tool and matched.

        The MCP server resolves postings through its search tool rather
        than a by-URL fetch, so this runs one search seeded with the URL's
        own slug and returns the posting whose URL matches. A server whose
        tool cannot be seeded this way returns no match, which is an honest
        "not found" rather than a half-fetched posting.
        """
        payload = await self._call_tool({self._search_arg: job_url, "url": job_url, "limit": 1})
        for entry in _postings(payload):
            mapped = _raw_job(entry)
            if mapped is not None and mapped.url == job_url:
                return mapped
        raise PermanentError(
            "the MCP source has no posting for that URL",
            details={"url": job_url},
        )

    async def supports_application(self) -> bool:
        """An MCP searcher returns postings; it does not apply on its own.

        Applications through the posting's employer flow — the generic ATS
        adapter or a manual handoff — exactly as for an aggregator.
        """
        return False

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    # -- internals ------------------------------------------------------

    def _arguments(self, query: JobQuery) -> dict[str, Any]:
        """The tool arguments one query becomes.

        The free-text query goes under the configured ``search_arg``; the
        location, limit and a remote flag ride along as the conventional
        names a job-search tool is expected to read. A tool that ignores
        them simply answers with its own breadth, which the pipeline then
        filters — the same contract a native board's ``search`` has.
        """
        arguments: dict[str, Any] = {self._search_arg: " ".join(query.keywords)}
        if query.location:
            arguments["location"] = query.location
        arguments["limit"] = query.limit
        if query.remote_only:
            arguments["remote"] = True
        return arguments

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout)
            self._owns_client = True
        return self._client

    async def _call_tool(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """One JSON-RPC ``tools/call``, returning the ``result`` object.

        A transport failure or a reference-level JSON-RPC ``error`` is a
        transient refusal the pipeline's bounded retry may retry; a
        ``result`` that reports ``isError`` is a permanent one. Neither is
        guessed at: the exception carries the reason and the pipeline
        records the source as skipped.
        """
        self._next_id += 1
        body = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": "tools/call",
            "params": {"name": self._tool_name, "arguments": dict(arguments)},
        }
        headers = {"Accept": "application/json, text/event-stream"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            response = await self._http().post(self._endpoint, json=body, headers=headers)
        except httpx.TransportError as exc:
            raise TransientError(
                f"MCP request failed: {exc}", details={"endpoint": self._endpoint}
            ) from exc
        if response.status_code >= 500:
            raise TransientError(
                "MCP server returned a server error",
                details={"endpoint": self._endpoint, "status": response.status_code},
            )
        if response.status_code >= 400:
            raise PermanentError(
                "MCP server refused the call",
                details={"endpoint": self._endpoint, "status": response.status_code},
            )
        payload = _json_object(response)
        if "error" in payload and isinstance(payload["error"], Mapping):
            raise TransientError(
                "MCP server reported a JSON-RPC error",
                details={"endpoint": self._endpoint},
            )
        result = payload.get("result")
        if not isinstance(result, Mapping):
            raise PermanentError(
                "malformed MCP response: no result object",
                details={"endpoint": self._endpoint},
            )
        if result.get("isError"):
            raise PermanentError(
                "the MCP tool reported an error",
                details={"endpoint": self._endpoint, "tool": self._tool_name},
            )
        return dict(result)


def _json_object(response: httpx.Response) -> dict[str, Any]:
    """The response body as a JSON object, or a named refusal."""
    try:
        payload = response.json()
    except ValueError as exc:
        raise PermanentError(
            "malformed MCP response: not JSON",
            details={"url": str(response.url)},
        ) from exc
    if not isinstance(payload, Mapping):
        raise PermanentError(
            "malformed MCP response: not an object",
            details={"url": str(response.url)},
        )
    return dict(payload)


def _postings(result: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The posting list a tool result carries, wherever it hides it.

    A structured payload is preferred; failing that, any JSON carried as
    text in ``content`` is decoded and read the same way. The first
    list-of-objects found — directly, or under one of the conventional
    list keys — is the answer; an empty result is an empty list, never an
    error, because a search that matched nothing is a real answer.
    """
    for candidate in (result.get("structuredContent"), result):
        found = _list_from_mapping(candidate)
        if found is not None:
            return found
    for item in result.get("content", ()) or ():
        if isinstance(item, Mapping) and item.get("type") == "text":
            text = item.get("text")
            if isinstance(text, str):
                decoded = _maybe_json(text)
                found = _list_from_mapping(decoded)
                if found is not None:
                    return found
    return []


def _list_from_mapping(value: Any) -> list[Mapping[str, Any]] | None:
    """The posting list inside ``value``, or None when there is none.

    ``value`` itself being a list of objects counts, as does a mapping
    that holds one under a conventional list key. Anything else is no
    match — the caller tries the next shape.
    """
    if isinstance(value, list):
        return [item for item in value if isinstance(item, Mapping)]
    if isinstance(value, Mapping):
        for key in _LIST_KEYS:
            inner = value.get(key)
            if isinstance(inner, list):
                return [item for item in inner if isinstance(item, Mapping)]
    return None


def _maybe_json(text: str) -> Any:
    """``text`` decoded as JSON, or the text itself when it is not JSON."""
    try:
        return json.loads(text)
    except ValueError:
        return text


def _first(entry: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in entry and entry[key] not in (None, ""):
            return entry[key]
    return None


def _raw_job(entry: Mapping[str, Any]) -> RawJob | None:
    """One MCP posting dict as a ``RawJob``, or None when unusable.

    Field names are read tolerantly because MCP servers disagree; the
    title and URL are the two that must survive, because a posting
    without them is not one a candidate could act on.
    """
    title = _first(entry, ("title", "name", "position", "role"))
    url = _first(entry, ("url", "apply_url", "link", "job_url", "applyUrl"))
    title_text = str(title).strip() if isinstance(title, str) else ""
    url_text = str(url).strip() if isinstance(url, str) else ""
    if not title_text or not url_text:
        return None
    company = _first(entry, ("company", "company_raw", "employer", "organization", "company_name"))
    location = _first(entry, ("location", "location_raw", "city", "place"))
    salary = _first(entry, ("salary", "salary_raw", "compensation", "pay"))
    currency = _first(entry, ("currency", "currency_raw"))
    employment = _first(entry, ("employment_type", "job_type", "type", "employmentType"))
    seniority = _first(entry, ("seniority", "seniority_raw", "level", "experience_level"))
    tags = _first(entry, ("tags", "skills", "technologies", "labels"))
    return RawJob(
        source="mcp",
        external_id=str(_first(entry, ("id", "external_id", "slug")) or url_text),
        url=url_text,
        title=title_text,
        description_html=_description(entry),
        company_raw=str(company).strip() if isinstance(company, str) else "",
        location_raw=str(location).strip() if isinstance(location, str) else None,
        remote=_remote(entry, location),
        salary_raw=str(salary).strip() if isinstance(salary, str) else None,
        currency_raw=str(currency).strip().upper() if isinstance(currency, str) else None,
        posted_at=_posted_at(_first(entry, ("posted_at", "date_posted", "created_at", "date"))),
        employment_type=str(employment).strip() if isinstance(employment, str) else None,
        seniority_raw=str(seniority).strip() if isinstance(seniority, str) else None,
        tags=_tags(tags),
        raw=dict(entry),
    )


def _description(entry: Mapping[str, Any]) -> str:
    """The posting's description payload, whatever key it is under."""
    value = _first(entry, ("description_html", "description", "details", "summary", "text"))
    return value if isinstance(value, str) else ""


def _remote(entry: Mapping[str, Any], location: Any) -> bool | None:
    """The posting's work model, inferred only from an explicit statement.

    A boolean field wins; otherwise "remote" in the location text reads as
    remote. Neither present stays unknown, because silently treating an
    unstated work model as on-site would filter out good postings.
    """
    explicit = entry.get("remote")
    if isinstance(explicit, bool):
        return explicit
    if isinstance(explicit, str):
        lowered = explicit.strip().casefold()
        if lowered in {"true", "yes", "remote", "1"}:
            return True
        if lowered in {"false", "no", "on-site", "onsite", "0"}:
            return False
    if isinstance(location, str) and "remote" in location.casefold():
        return True
    return None


def _posted_at(value: Any) -> datetime | None:
    """The posting's date from an ISO string or epoch seconds, or None.

    Optional enrichment: a value that will not parse is an unknown date,
    never an error, so one oddly-dated posting never costs the rest.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


def _tags(value: Any) -> tuple[str, ...]:
    """The posting's tags as a tuple of non-blank strings."""
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(item).strip() for item in value if isinstance(item, str) and item.strip())


__all__ = ["MCPSource"]
