"""The Wuzzuf source: EXPERIMENTAL, unofficial, and allowed to break.

Wuzzuf publishes no API. The JSON endpoints its own web app calls answer
without a key, and this adapter reads them: a keyword search returns job ids
and company names, and one batched request returns the full postings for
those ids. Nothing here is a documented contract, so the adapter is built to
fail loudly and cleanly:

* a response whose shape no longer matches raises `PermanentError` with a
  message that names the break, so the run records the source as failed with
  a reason instead of reporting an empty board;
* a blocked, throttled or erroring site raises the same classified errors as
  every other source, and the discovery loop records the skip and continues;
* volume stays low: at most two search pages and one batched detail request
  per keyword query, paced, and cached for fifteen minutes.

`robots.txt` is checked for every request through the shared polite client.
The postings are Egyptian by construction, so the eligibility and role gates
in the application layer still decide what the candidate sees.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.domain.common.errors import PermanentError
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.sources.feed_cache import TtlCache
from app.infrastructure.sources.polite import PoliteClient, json_object

BASE_URL = "https://wuzzuf.net"
CONTENT_TYPE = "application/vnd.api+json"
PAGE_SIZE = 15
MAX_PAGES = 2
CACHE_SECONDS = 900.0
_CAIRO = ZoneInfo("Africa/Cairo")


class WuzzufSource:
    """Egyptian postings from Wuzzuf's web-app endpoints (experimental)."""

    name = "wuzzuf"

    def __init__(
        self,
        *,
        base_url: str = BASE_URL,
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.5,
        monotonic: Callable[[], float] = time.monotonic,
        http: PoliteClient | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._http = http or PoliteClient(
            label="Wuzzuf",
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

    async def search(self, query: JobQuery) -> list[RawJob]:
        keywords = " ".join(query.keywords).strip()
        pages = max(1, min(MAX_PAGES, math.ceil(max(query.limit, 1) / PAGE_SIZE)))
        key = (keywords, pages)
        return list(await self._cache.get(key, lambda: self._load(keywords, pages)))

    async def get_job(self, job_url: str) -> RawJob:
        marker = "/jobs/p/"
        slug = job_url.split(marker, 1)[1].split("?", 1)[0].strip("/") if marker in job_url else ""
        if not slug:
            raise PermanentError("not a Wuzzuf posting URL", details={"url": job_url})
        # The slug starts with the posting's short code, which the API does not
        # accept; the full-text search by the slug's words finds the posting.
        title_words = " ".join(slug.split("-")[1:6])
        for job in await self.search(JobQuery(keywords=(title_words,), limit=PAGE_SIZE)):
            if job.url.rstrip("/").endswith(slug):
                return job
        raise PermanentError("no Wuzzuf posting at that URL", details={"url": job_url})

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        await self._http.close()

    async def _load(self, keywords: str, pages: int) -> list[RawJob]:
        companies: dict[str, str] = {}
        for page in range(pages):
            body = {
                "startIndex": page * PAGE_SIZE,
                "pageSize": PAGE_SIZE,
                "longitude": "0",
                "latitude": "0",
                "query": keywords,
                "searchFilters": {},
            }
            response = await self._http.post_json(
                f"{self._base}/api/search/job",
                body,
                content_type=CONTENT_TYPE,
                headers={"Accept": CONTENT_TYPE},
            )
            found = _search_hits(json_object(response, label="Wuzzuf"))
            companies.update(found)
            if len(found) < PAGE_SIZE:
                break
        if not companies:
            return []
        return await self._details(list(companies), companies)

    async def _details(self, ids: Sequence[str], companies: dict[str, str]) -> list[RawJob]:
        query = "&".join(f"filter[other][ids][]={ident}" for ident in ids)
        response = await self._http.get(
            f"{self._base}/api/job?{query}", headers={"Accept": CONTENT_TYPE}
        )
        data = json_object(response, label="Wuzzuf").get("data")
        if not isinstance(data, list):
            raise PermanentError("Wuzzuf response shape changed: job details have no data list")
        jobs = [job for entry in data if (job := _job(entry, companies, self._base)) is not None]
        if data and not jobs:
            raise PermanentError("Wuzzuf response shape changed: no job detail could be read")
        return jobs


def _search_hits(payload: dict[str, Any]) -> dict[str, str]:
    """Job id to company name for one search page, or a loud error on a changed shape."""
    data = payload.get("data")
    if not isinstance(data, list):
        raise PermanentError("Wuzzuf response shape changed: the search has no data list")
    hits: dict[str, str] = {}
    for entry in data:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            continue
        hits[entry["id"]] = _computed(entry, "company_name")
    if data and not hits:
        raise PermanentError("Wuzzuf response shape changed: search hits carry no ids")
    return hits


def _computed(entry: dict[str, Any], name: str) -> str:
    attributes = entry.get("attributes")
    fields = attributes.get("computedFields") if isinstance(attributes, dict) else None
    for field in fields if isinstance(fields, list) else []:
        if isinstance(field, dict) and field.get("name") == name:
            value = field.get("value")
            if isinstance(value, list) and value and isinstance(value[0], str):
                return value[0].strip()
    return ""


def _name(value: Any) -> str:
    return str(value.get("name") or "").strip() if isinstance(value, dict) else ""


def _location(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    parts = [_name(value.get(key)) for key in ("area", "city", "country")]
    return ", ".join(part for part in parts if part) or None


def _posted(value: Any) -> datetime | None:
    try:
        return datetime.strptime(str(value), "%m/%d/%Y %H:%M:%S").replace(tzinfo=_CAIRO)
    except ValueError:
        return None


def _label(value: Any, key: str) -> str | None:
    """A lookup object's `key` (`{"code": "EGP", ...}`), or a plain string as it is."""
    if isinstance(value, dict):
        value = value.get(key)
    return str(value).strip() or None if value is not None else None


def _salary(value: Any) -> tuple[str | None, str | None]:
    if not isinstance(value, dict):
        return None, None
    low, high = value.get("min"), value.get("max")
    nums = [int(n) for n in (low, high) if isinstance(n, int | float) and n > 0]
    if not nums:
        return None, None
    currency = _label(value.get("currency"), "code")
    amount = " - ".join(f"{n:,}" for n in nums)
    period = _label(value.get("period"), "name") or ""
    text = " ".join(part for part in (currency, amount) if part)
    return (f"{text} / {period}" if period else text), currency


def _job(entry: Any, companies: dict[str, str], base: str) -> RawJob | None:
    if not isinstance(entry, dict) or not isinstance(entry.get("attributes"), dict):
        return None
    attributes: dict[str, Any] = entry["attributes"]
    ident = str(entry.get("id") or "")
    title = str(attributes.get("title") or "").strip()
    uri = str(attributes.get("uri") or "").strip("/")
    if not ident or not title or not uri or attributes.get("status") not in (None, "active"):
        return None
    arrangement = attributes.get("workplaceArrangement")
    mode = str(arrangement.get("displayedName") or "") if isinstance(arrangement, dict) else ""
    types = attributes.get("workTypes")
    keywords = attributes.get("keywords")
    salary, currency = _salary(attributes.get("salary"))
    description = "".join(
        str(attributes.get(part) or "") for part in ("description", "requirements")
    )
    return RawJob(
        source="wuzzuf",
        external_id=ident,
        url=f"{base}/{uri}",
        title=title,
        description_html=description,
        company_raw=companies.get(ident, ""),
        location_raw=_location(attributes.get("location")),
        remote=True if mode.lower() == "remote" else None,
        salary_raw=salary,
        currency_raw=currency,
        posted_at=_posted(attributes.get("postedAt")),
        employment_type=(_name(types[0]) or None) if isinstance(types, list) and types else None,
        seniority_raw=_name(attributes.get("careerLevel")) or None,
        tags=tuple(_name(k) for k in keywords if _name(k)) if isinstance(keywords, list) else (),
        raw={"workplace_arrangement": mode, "experimental": True},
    )


__all__ = ["WuzzufSource"]
