"""The Bayt source, read through the open-source JobSpy library.

JobSpy is a normal dependency (MIT licensed) and only its Bayt scraper is
asked for: `site_name` is always `["bayt"]`, so the library's other boards
are never contacted. Bayt publishes no API and its scraper reads the public
search pages, so this source is EXPERIMENTAL: a markup change shows up as an
empty or failing scrape, and the adapter turns both into a classified error
rather than a silent empty result.

The library is synchronous and imported lazily, so a deployment without it
(or with a broken install) gets a clear `PermanentError` when the source is
used, never an import crash at start-up. The scrape runs in a worker thread
and is cached for thirty minutes. Bayt's `robots.txt` is checked against the
search path before every scrape. Search is read for Egypt; the application's
role and eligibility gates decide what the candidate sees.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from html import unescape
from typing import Any

from app.domain.common.errors import PermanentError, TransientError
from app.domain.job.country_names import country_name
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.sources.feed_cache import TtlCache
from app.infrastructure.sources.polite import PoliteClient

SITE = "bayt"
BASE_URL = "https://www.bayt.com"
CACHE_SECONDS = 1800.0
RESULTS_WANTED = 20

#: Statuses that mean the posting itself is gone.
_GONE_STATUSES: frozenset[int] = frozenset({404, 410})

_LD_JSON = re.compile(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', re.S | re.I)

Scrape = Callable[..., Any]


def _jobspy_scrape() -> Scrape:
    try:
        from jobspy import scrape_jobs
    except Exception as exc:  # a missing or broken install is a clear status, not a crash
        raise PermanentError(
            "the JobSpy library is not usable here; Bayt is unavailable",
            details={"reason": type(exc).__name__},
        ) from exc
    return scrape_jobs


class BaytSource:
    """Egyptian postings from Bayt via JobSpy's Bayt scraper (experimental)."""

    name = "bayt"

    def __init__(
        self,
        *,
        scrape: Scrape | None = None,
        http: PoliteClient | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        results_wanted: int = RESULTS_WANTED,
    ) -> None:
        self._scrape = scrape
        self._http = http or PoliteClient(label="Bayt", respect_robots=True)
        self._cache = TtlCache(monotonic, CACHE_SECONDS)
        self._results_wanted = results_wanted

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:
        term = " ".join(query.keywords).strip()
        # Bayt covers the Middle East and North Africa. The place searched is
        # the user's own choice: none given means no place is sent.
        place = (query.location or (query.locations[0] if query.locations else "")).strip()
        return list(await self._cache.get((term, place), lambda: self._load(term, place)))

    async def get_job(self, job_url: str) -> RawJob:
        """Read one posting from its own page.

        A search scrape answers the query, not the URL, and its rows carry no
        description - which is why a posting could not be refreshed and why
        every Bayt posting looked like it named no technology at all. The
        posting page itself publishes a JSON-LD `JobPosting` with the body, so
        that is what is read here.
        """
        await self._http.ensure_allowed(job_url)
        response = await self._http.get(job_url)
        if response.status_code in _GONE_STATUSES:
            raise PermanentError(
                "Bayt posting is gone",
                details={"url": job_url, "status": response.status_code},
            )
        if response.status_code >= 400:
            raise TransientError(
                f"Bayt answered {response.status_code} for a posting",
                details={"url": job_url},
            )
        job = _posting_from_page(response.text, job_url)
        if job is None:
            raise PermanentError("no Bayt posting with that URL", details={"url": job_url})
        return job

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        await self._http.close()

    async def _load(self, term: str, place: str) -> list[RawJob]:
        scrape = self._scrape or _jobspy_scrape()
        await self._http.ensure_allowed(_search_url(term))
        try:
            frame = await asyncio.to_thread(
                scrape,
                site_name=[SITE],
                search_term=term or None,
                location=place or None,
                results_wanted=self._results_wanted,
                verbose=0,
            )
        except PermanentError:
            raise
        except Exception as exc:
            raise TransientError(
                f"Bayt scrape failed: {type(exc).__name__}", details={"reason": str(exc)[:200]}
            ) from exc
        records = _records(frame)
        jobs = [job for record in records if (job := _job(record)) is not None]
        if records and not jobs:
            raise PermanentError("Bayt answered but no posting could be read")
        return jobs


def _search_url(term: str) -> str:
    slug = "-".join(term.lower().split())
    return f"{BASE_URL}/en/egypt/jobs/{slug}-jobs/" if slug else f"{BASE_URL}/en/egypt/jobs/"


def _records(frame: Any) -> list[dict[str, Any]]:
    to_dict = getattr(frame, "to_dict", None)
    if to_dict is None:
        raise PermanentError("Bayt returned something other than a table of postings")
    records = to_dict("records")
    return [r for r in records if isinstance(r, dict)]


def _text(value: Any) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return unescape(str(value)).strip()


def _posted(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def _posting_from_page(page: str, url: str) -> RawJob | None:
    """The posting a page publishes as JSON-LD, or `None` when it publishes none."""
    for block in _LD_JSON.findall(page or ""):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and str(item.get("@type", "")).lower() == "jobposting":
                return _job_from_ld(item, url)
    return None


def _job_from_ld(item: dict[str, Any], url: str) -> RawJob | None:
    title = _text(item.get("title"))
    if not title:
        return None
    organisation = item.get("hiringOrganization")
    company = _text(organisation.get("name")) if isinstance(organisation, dict) else ""
    employment = item.get("employmentType")
    remote = True if str(item.get("jobLocationType") or "").upper() == "TELECOMMUTE" else None
    return RawJob(
        source="bayt",
        external_id=_posting_id(url),
        url=url,
        title=title,
        description_html=_text(item.get("description")),
        company_raw=company,
        location_raw=_place(item.get("jobLocation")),
        remote=remote,
        posted_at=_posted(item.get("datePosted")),
        employment_type=_text(employment) if isinstance(employment, str) else None,
        raw={"experimental": True, "via": "ld+json"},
    )


def _posting_id(url: str) -> str:
    """`bayt-<number>`, the identity the listing scrape stamps on the same posting."""
    match = re.search(r"-(\d+)/?$", url.split("?", 1)[0])
    return f"bayt-{match.group(1)}" if match else url


def _place(job_location: Any) -> str | None:
    """The posting's place, written the way a person reads it."""
    address = job_location.get("address") if isinstance(job_location, dict) else None
    if not isinstance(address, dict):
        return None
    code = _text(address.get("addressCountry"))
    parts = [
        _text(address.get("addressLocality")),
        _text(address.get("addressRegion")),
        country_name(code) or code,
    ]
    unique = [part for index, part in enumerate(parts) if part and part not in parts[:index]]
    return ", ".join(unique) or None


def _salary(record: dict[str, Any]) -> tuple[str | None, str | None]:
    low, high = record.get("min_amount"), record.get("max_amount")
    nums = [
        int(v) for v in (low, high) if isinstance(v, int | float) and not math.isnan(v) and v > 0
    ]
    if not nums:
        return None, None
    currency = _text(record.get("currency")) or None
    amount = " - ".join(f"{n:,}" for n in nums)
    interval = _text(record.get("interval"))
    text = " ".join(part for part in (currency, amount) if part)
    return (f"{text} / {interval}" if interval else text), currency


def _job(record: dict[str, Any]) -> RawJob | None:
    title, url = _text(record.get("title")), _text(record.get("job_url"))
    if not title or not url:
        return None
    salary, currency = _salary(record)
    remote = record.get("is_remote")
    return RawJob(
        source="bayt",
        external_id=_text(record.get("id")) or url,
        url=url,
        title=title,
        description_html=_text(record.get("description")),
        company_raw=_text(record.get("company")),
        location_raw=_text(record.get("location")) or None,
        remote=remote if isinstance(remote, bool) else None,
        salary_raw=salary,
        currency_raw=currency,
        posted_at=_posted(record.get("date_posted")),
        employment_type=_text(record.get("job_type")) or None,
        seniority_raw=_text(record.get("job_level")) or None,
        raw={"experimental": True, "via": "jobspy"},
    )


__all__ = ["BaytSource"]
