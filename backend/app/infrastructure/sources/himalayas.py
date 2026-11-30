"""The Himalayas remote-jobs source.

Himalayas publishes a free JSON API with no key. Its terms ask for three
things this adapter keeps: the posting's own `applicationLink` is carried
unchanged for the apply step, the posting's Himalayas page is the visible
link back to the source, and a posting past its expiry is dropped.

The search endpoint is used when the query names keywords, because the
unfiltered browse feed is the whole board and a keyword search is one small
request; with no keywords the first browse page is read. Both are cached, and
only the first page of a search is read, which is also all the site's
`robots.txt` allows for paged URLs.

A posting with no `locationRestrictions` is open worldwide; one that lists
countries is carried with the list, so the Egypt-eligibility gate in the
application layer decides, not this adapter.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote_plus, urlsplit

import httpx

from app.domain.common.errors import PermanentError
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.sources.feed_cache import TtlCache
from app.infrastructure.sources.polite import PoliteClient, json_object

BASE_URL = "https://himalayas.app"
ATTRIBUTION = "Jobs by Himalayas (https://himalayas.app)"
#: A search answer is reused this long, so one cycle's repeated queries cost one request.
CACHE_SECONDS = 900.0


class HimalayasSource:
    """Remote postings from the Himalayas public API."""

    name = "himalayas"

    def __init__(
        self,
        *,
        base_url: str = BASE_URL,
        client: httpx.AsyncClient | None = None,
        rate_limit_per_host_rps: float = 0.5,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        http: PoliteClient | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._http = http or PoliteClient(
            label="Himalayas",
            client=client,
            rate_limit_per_host_rps=rate_limit_per_host_rps,
            monotonic=monotonic,
        )
        self._now = now
        self._cache = TtlCache(monotonic, CACHE_SECONDS)

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:
        keywords = " ".join(query.keywords).strip()
        url = (
            f"{self._base}/jobs/api/search?q={quote_plus(keywords)}"
            if keywords
            else f"{self._base}/jobs/api?limit=20"
        )
        entries: list[Any] = await self._cache.get(url, lambda: self._load(url))
        now = self._now()
        jobs = [job for entry in entries if (job := _job(entry, now)) is not None]
        if entries and not jobs:
            raise PermanentError("Himalayas answered but no posting could be read")
        return jobs

    async def get_job(self, job_url: str) -> RawJob:
        """One posting by its page URL, through the API's single-job check."""
        parts = urlsplit(job_url.strip())
        path = parts.path.rstrip("/")
        if parts.hostname not in {"himalayas.app", "www.himalayas.app"} or "/jobs/" not in path:
            raise PermanentError("not a Himalayas posting URL", details={"url": job_url})
        payload = json_object(
            await self._http.get(f"{self._base}/jobs/api{path}"), label="Himalayas"
        )
        job = _job(payload.get("job"), self._now())
        if job is None:
            raise PermanentError("no open Himalayas posting at that URL", details={"url": job_url})
        return job

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        await self._http.close()

    async def _load(self, url: str) -> list[Any]:
        payload = json_object(await self._http.get(url), label="Himalayas")
        jobs = payload.get("jobs")
        if not isinstance(jobs, list):
            raise PermanentError("malformed Himalayas payload: no jobs list")
        return jobs


def _number(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value) if value > 0 else None


def _salary(entry: dict[str, Any]) -> tuple[str | None, str | None]:
    low, high = _number(entry.get("minSalary")), _number(entry.get("maxSalary"))
    currency = str(entry.get("currency") or "").strip() or None
    if not (low or high):
        return None, currency
    period = str(entry.get("salaryPeriod") or "").strip()
    amount = f"{low:,} - {high:,}" if low and high else f"{(low or high):,}"
    text = " ".join(part for part in (currency, amount) if part)
    return (f"{text} / {period}" if period else text), currency


def _moment(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _strings(value: Any) -> tuple[str, ...]:
    return tuple(str(v) for v in value if isinstance(v, str)) if isinstance(value, list) else ()


def _with_reach(restrictions: tuple[str, ...], description: str) -> str:
    """The description, opened by the posting's own location statement.

    The residence-eligibility gate reads the description text, and Himalayas
    keeps the restriction in `locationRestrictions`, so it is restated as a
    plain sentence: remote in the listed countries, or worldwide when none
    are listed. Nothing is inferred beyond what the field says.
    """
    reach = f"remote in {', '.join(restrictions)} only" if restrictions else "remote worldwide"
    return f"<p>This role is {reach}.</p>{description}"


def _job(entry: Any, now: datetime) -> RawJob | None:
    if not isinstance(entry, dict):
        return None
    title = str(entry.get("title") or "").strip()
    page = str(entry.get("guid") or "").strip()
    if not title or not page:
        return None
    expires = _moment(entry.get("expiryDate"))
    if expires is not None and expires <= now:
        return None
    restrictions = _strings(entry.get("locationRestrictions"))
    salary, currency = _salary(entry)
    seniority = _strings(entry.get("seniority"))
    raw = dict(entry)
    raw["attribution"] = ATTRIBUTION
    return RawJob(
        source="himalayas",
        external_id=page,
        url=page,
        title=title,
        description_html=_with_reach(restrictions, str(entry.get("description") or "")),
        company_raw=str(entry.get("companyName") or ""),
        location_raw=", ".join(restrictions) if restrictions else "Worldwide",
        remote=True,
        salary_raw=salary,
        currency_raw=currency,
        posted_at=_moment(entry.get("pubDate")),
        employment_type=str(entry.get("employmentType") or "").strip() or None,
        seniority_raw=seniority[0] if seniority else None,
        tags=_strings(entry.get("categories")),
        raw=raw,
    )


__all__ = ["ATTRIBUTION", "HimalayasSource"]
