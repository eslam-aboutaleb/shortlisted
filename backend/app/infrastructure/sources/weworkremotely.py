"""The We Work Remotely source, read from its public RSS feed.

The feed is the site's own published syndication, so it is read the way a
feed reader reads it: one request for the whole-board feed, cached, with the
posting's page on We Work Remotely kept as the link back. Filtering by
keyword, region and role is the application layer's job; this adapter only
maps items onto `RawJob`.

The item title reads `Company: Role`, and `region` carries the posting's
restriction ("Anywhere in the World", "USA Only"). The region goes into
`location_raw` untouched, so a posting that excludes Egypt is excluded by the
same gate that handles every other source.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree

import httpx

from app.domain.common.errors import PermanentError
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.sources.feed_cache import TtlCache
from app.infrastructure.sources.polite import PoliteClient

FEED_URL = "https://weworkremotely.com/remote-jobs.rss"
ATTRIBUTION = "Jobs from We Work Remotely (https://weworkremotely.com)"
CACHE_SECONDS = 1800.0
#: The largest feed body read; the real feed is a few hundred kilobytes.
MAX_FEED_BYTES = 8 * 1024 * 1024


class WeWorkRemotelySource:
    """Remote postings from the We Work Remotely RSS feed."""

    name = "weworkremotely"

    def __init__(
        self,
        *,
        feed_url: str = FEED_URL,
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.5,
        monotonic: Callable[[], float] = time.monotonic,
        http: PoliteClient | None = None,
    ) -> None:
        self._feed_url = feed_url
        self._http = http or PoliteClient(
            label="We Work Remotely",
            client=client,
            rate_limit_per_host_rps=rate_limit_per_host_rps,
            monotonic=monotonic,
        )
        self._cache = TtlCache(monotonic, CACHE_SECONDS)

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002 - the Protocol signature
        return list(await self._cache.get("feed", self._load))

    async def get_job(self, job_url: str) -> RawJob:
        wanted = job_url.strip().rstrip("/").lower()
        for job in await self.search(JobQuery(keywords=())):
            if job.url.rstrip("/").lower() == wanted:
                return job
        raise PermanentError("no We Work Remotely posting with that URL", details={"url": job_url})

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        await self._http.close()

    async def _load(self) -> list[RawJob]:
        response = await self._http.get(self._feed_url)
        if len(response.content) > MAX_FEED_BYTES:
            raise PermanentError("We Work Remotely feed is larger than expected")
        try:
            root = ElementTree.fromstring(response.text)  # noqa: S314 - size-capped, no external entities
        except ElementTree.ParseError as exc:
            raise PermanentError("malformed We Work Remotely feed: not XML") from exc
        if root.tag != "rss" or root.find("channel") is None:
            # An HTML interstitial can parse as XML; it is a break, not an empty board.
            raise PermanentError("malformed We Work Remotely feed: not an RSS document")
        items = root.findall("./channel/item")
        jobs = [job for item in items if (job := _job(item)) is not None]
        if items and not jobs:
            raise PermanentError("We Work Remotely answered but no item could be read")
        return jobs


def _text(item: ElementTree.Element, tag: str) -> str:
    found = item.find(tag)
    return (found.text or "").strip() if found is not None else ""


def _date(value: str) -> datetime | None:
    try:
        return parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        return None


def _with_reach(place: str, description: str) -> str:
    """The description, opened by the feed's own region statement.

    The residence-eligibility gate reads the description text, and the feed
    keeps the restriction ("USA Only") in a separate field, so the restriction
    is restated as a plain sentence the gate can read. Nothing is inferred:
    the sentence says exactly what the `region` field says.
    """
    return f"<p>Remote. Location: {place}.</p>{description}" if place else description


def _job(item: ElementTree.Element) -> RawJob | None:
    heading = _text(item, "title")
    url = _text(item, "link") or _text(item, "guid")
    if not heading or not url:
        return None
    company, sep, role = heading.partition(": ")
    if not sep:
        company, role = "", heading
    place = ", ".join(
        part
        for part in (_text(item, "region"), _text(item, "state"), _text(item, "country"))
        if part
    )
    skills = _text(item, "skills")
    raw: dict[str, Any] = {
        "category": _text(item, "category"),
        "expires_at": _text(item, "expires_at"),
        "attribution": ATTRIBUTION,
    }
    return RawJob(
        source="weworkremotely",
        external_id=_text(item, "guid") or url,
        url=url,
        title=role.strip(),
        description_html=_with_reach(place, _text(item, "description")),
        company_raw=company.strip(),
        location_raw=place or None,
        remote=True,
        posted_at=_date(_text(item, "pubDate")),
        employment_type=_text(item, "type") or None,
        tags=tuple(t.strip() for t in skills.split(",") if t.strip()),
        raw=raw,
    )


__all__ = ["ATTRIBUTION", "WeWorkRemotelySource"]
