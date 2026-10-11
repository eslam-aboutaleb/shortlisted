"""The Teamtailor boards adapter.

Teamtailor public boards need no
authentication: the board slug is the whole
credential. Every Teamtailor career site
exposes a zero-auth XML jobs feed at
`https://<slug>.teamtailor.com/jobs.rss`,
and this adapter parses that feed onto
`RawJob` and nothing else — filtering,
scoring and dedup happen in the application
layer, so this adapter can never decide what
the candidate sees.

The feed is parsed in-process with the
standard-library XML parser rather than an
added dependency. Two feed quirks are
handled deliberately:

* Teamtailor feeds carry HTML entities
  (`&nbsp;` and friends) that XML does not
  predefine, so every `&` that does not
  already open a valid XML entity is escaped
  before parsing and the extracted text is
  HTML-unescaped afterwards. Failing to do
  so would make a well-formed feed unparseable.
* Job `<link>`s frequently live on a branded
  custom domain rather than on teamtailor.com,
  so only the scheme is pinned when a link is
  kept, never the host.

The feed carries every posting with its
description, so `search` is one request and
`get_job` resolves a posting by matching the
feed's own links against the URL. There is no
per-posting endpoint to call.

The retry policy lives in the shared
`sources.client` helpers, so this adapter and
the Greenhouse one cannot drift apart on how a
throttle is handled: 429 is transient with
capped exponential backoff and jitter, a
readable `Retry-After` is honoured, every
other 4xx is permanent and a 5xx is transient.
"""

from __future__ import annotations

import email.utils
import html
import random
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse
from xml.etree import ElementTree

import httpx

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.sources.client import (
    MAX_BACKOFF_SECONDS,
    RateLimiter,
    Sleeper,
    backoff_for_response,
    build_source_client,
    sleep,
)

FEED_PATH = "/jobs.rss"

#: How many times a 429 is retried before giving up.
MAX_RATE_LIMIT_RETRIES = 3
#: The backoff when a 429 carries no `Retry-After`.
DEFAULT_BACKOFF_SECONDS = 2.0

#: An `&` that does not already open a valid XML
#: entity reference. HTML entities the feed carries
#: (`&nbsp;`, `&copy;`, ...) match this and are
#: escaped so the XML parser accepts the document.
_XML_ENTITY_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")

#: A board slug is one DNS label: it becomes a hostname.
SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")

#: The largest feed this adapter parses, in characters.
#: `xml.etree` never resolves external entities, but it
#: does expand internal ones, so a bounded document is
#: what bounds that amplification.
MAX_FEED_CHARS = 16 * 1024 * 1024

_Jitter = Callable[[], float]


class TeamtailorSource:
    """The public jobs feed of one Teamtailor board."""

    name = "teamtailor"

    def __init__(
        self,
        board_slug: str,
        *,
        company: str = "",
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.5,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Sleeper = sleep,
        jitter: _Jitter = random.random,
    ) -> None:
        slug = board_slug.strip().lower()
        if slug and not SLUG_PATTERN.match(slug):
            # The slug is interpolated into the request
            # host, so a value that is not a single DNS
            # label would send the request to a host the
            # deployment never named. An empty slug is
            # not invalid, merely unconfigured.
            raise PermanentError(
                "invalid Teamtailor board slug: it must be a single DNS label",
                details={"slug": slug},
            )
        self._board_slug = slug
        self._company = company
        self._feed_url = f"https://{slug}.teamtailor.com{FEED_PATH}"
        self._client = client
        self._owns_client = client is None
        self._limiter = RateLimiter(rate_limit_per_host_rps, clock=monotonic, sleeper=sleeper)
        self._sleeper = sleeper
        self._jitter = jitter

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return bool(self._board_slug)

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002 - the Protocol signature
        """Every posting on the board, in one feed.

        The RSS feed has no search or pagination
        parameters — a board is served whole — so
        the query's keywords and location are the
        application layer's to filter on, not this
        adapter's.
        """
        await self._limiter.acquire(self._host())
        response = await self._request("GET", self._feed_url)
        return _parse_feed(response.text, self._company)

    async def get_job(self, job_url: str) -> RawJob:
        """One posting by its canonical URL, description included.

        The feed carries every posting with its
        description, so the feed is fetched and the
        posting matched by its own link — the same
        payload, one request, no invented endpoint.
        """
        await self._limiter.acquire(self._host())
        response = await self._request("GET", self._feed_url)
        for job in _parse_feed(response.text, self._company):
            if job.url == job_url:
                return job
        raise PermanentError(
            "no Teamtailor posting with that URL on this board",
            details={"url": job_url, "board": self._board_slug},
        )

    async def supports_application(self) -> bool:
        """Teamtailor boards carry their own application flow."""
        return True

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = build_source_client()
            self._owns_client = True
        return self._client

    def _host(self) -> str:
        return f"{self._board_slug}.teamtailor.com"

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """One request, with a throttle handled the way Teamtailor is.

        A 429 is retried a bounded number of times — the
        delay comes from the response's own
        `Retry-After`, or from a capped exponential with
        jitter when it states none — and a throttle that
        never clears is a `TransientError`: the caller's
        policy decides whether to try again, and this
        adapter never mistakes a pause for a fault.
        """
        for attempt in range(MAX_RATE_LIMIT_RETRIES):
            try:
                response = await self._http().request(method, url, params=params)
            except httpx.TransportError as exc:
                raise TransientError(
                    f"Teamtailor request failed: {exc}",
                    details={"url": url},
                ) from exc
            if response.status_code == 429:
                if attempt == MAX_RATE_LIMIT_RETRIES - 1:
                    break
                await self._sleeper(
                    backoff_for_response(
                        response,
                        DEFAULT_BACKOFF_SECONDS,
                        attempt,
                        cap=MAX_BACKOFF_SECONDS,
                        rng=self._jitter,
                    )
                )
                continue
            if response.status_code >= 500:
                raise TransientError(
                    f"Teamtailor returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            if response.status_code >= 400:
                raise PermanentError(
                    f"Teamtailor returned {response.status_code}",
                    details={"url": url, "status": response.status_code},
                )
            return response
        raise TransientError(
            "Teamtailor rate limit did not clear",
            details={"url": url, "retries": MAX_RATE_LIMIT_RETRIES},
        )


def _parse_feed(text: str, company: str) -> list[RawJob]:
    """The feed's postings.

    A feed that does not parse is a broken board,
    which is a `PermanentError` rather than an
    empty list: an empty list would read as "no
    open roles" and stay cached, while a loud
    failure surfaces the change.
    """
    if len(text) > MAX_FEED_CHARS:
        raise PermanentError(
            "malformed Teamtailor feed: larger than the parse cap",
        )
    safe = _XML_ENTITY_RE.sub("&amp;", text)
    try:
        # The feed is untrusted, so it is parsed with the
        # standard-library parser deliberately: it never
        # resolves external entities, and the document is
        # size-capped above, which bounds internal entity
        # expansion.
        root = ElementTree.fromstring(safe)  # noqa: S314 - no external entities; size-capped input
    except ElementTree.ParseError as exc:
        raise PermanentError(
            "malformed Teamtailor feed: not parseable XML",
        ) from exc
    jobs: list[RawJob] = []
    for item in root.iter("item"):
        job = _item_job(item, company)
        if job is not None:
            jobs.append(job)
    return jobs


def _item_job(item: ElementTree.Element, company: str) -> RawJob | None:
    title = _local_text(item, "title")
    link = _clean_url(_local_text(item, "link"))
    if not title or not link:
        # A feed entry without a title or an https
        # link is not a posting a candidate could
        # act on, so it is dropped rather than
        # emitted half-formed.
        return None
    return RawJob(
        source="teamtailor",
        external_id=_external_id(link),
        url=link,
        title=title,
        description_html=_local_text(item, "description"),
        company_raw=company,
        location_raw=_location(item),
        remote=_remote(item),
        posted_at=_pub_date(_local_text(item, "pubDate")),
        tags=(),
        raw=_item_fields(item),
    )


def _local_text(item: ElementTree.Element, name: str) -> str:
    """The text of the item's first element with that local name.

    Teamtailor names its location elements with a
    namespace prefix (`tt:city`, `tt:country`), and
    the prefix is not registered with the parser, so
    elements are matched by local name — the part
    after any `}` — which is the same for the
    prefixed and unprefixed forms.
    """
    for element in item:
        if element.tag.rpartition("}")[-1] == name:
            return html.unescape(element.text or "").strip()
    return ""


def _item_fields(item: ElementTree.Element) -> dict[str, Any]:
    """The item's elements, keyed by local name.

    The raw payload is preserved for audit even
    though it is XML: a repeated element name
    becomes a list, a single one stays a string.
    """
    fields: dict[str, list[str]] = {}
    for element in item:
        name = element.tag.rpartition("}")[-1]
        fields.setdefault(name, []).append(element.text or "")
    return {name: values[0] if len(values) == 1 else values for name, values in fields.items()}


def _clean_url(value: str) -> str:
    """The posting's URL, when it is a well-formed https link.

    Job links frequently live on a branded custom
    domain, so — unlike the feed host — the link
    host is not pinned; only a well-formed https
    URL is kept, and anything else is dropped.
    """
    if not value:
        return ""
    try:
        parsed = urlparse(value)
    except ValueError:
        return ""
    if parsed.scheme != "https" or not parsed.netloc:
        return ""
    return value


def _external_id(link: str) -> str:
    """The posting id, which is the link's last path segment."""
    segments = [segment for segment in urlparse(link).path.split("/") if segment]
    return segments[-1] if segments else link


def _location(item: ElementTree.Element) -> str | None:
    """The posting's place, from the feed's `tt:` location tags.

    A posting that names no place but is flagged
    remote is remote — the flag is the only
    location fact the feed carries for it.
    """
    city = _local_text(item, "city")
    country = _local_text(item, "country")
    place = ", ".join(part for part in (city, country) if part)
    if place:
        return place
    if _remote(item) is True:
        return "Remote"
    return None


def _remote(item: ElementTree.Element) -> bool | None:
    """The posting's work model, from its `remoteStatus` tag.

    Only "fully" and "temporary" state remote work;
    any other value — including none — stays
    unknown rather than reading as on-site, because
    the feed's vocabulary is the board's to extend.
    """
    status = _local_text(item, "remoteStatus").lower()
    if status in ("fully", "temporary"):
        return True
    return None


def _pub_date(value: str) -> datetime | None:
    """The feed's `pubDate`, an RFC 822 timestamp.

    A naive timestamp is treated as UTC, because
    RFC 822 dates without a zone are served as
    UTC by the feeds that omit one; an unreadable
    date is an unknown date, never an error.
    """
    if not value:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


__all__ = ["TeamtailorSource"]
