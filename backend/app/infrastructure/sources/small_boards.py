"""Public career-board adapters for Recruitee, SmartRecruiters, Personio and Breezy.

Each platform serves a zero-auth feed per company. The adapters only map a
feed onto `RawJob`; filtering, screening and dedupe stay in the application
layer. A feed that is not the shape the platform documents is a
`PermanentError` (a broken board), never an empty list, so a changed format
shows up loudly instead of reading as "no open roles".

Feed content is untrusted data: slugs become hostnames only after a strict
DNS-label check, descriptions are kept as HTML for the posting guard to clean.
"""

from __future__ import annotations

import asyncio
import html
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from xml.etree import ElementTree

import httpx

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.sources.client import build_source_client

#: A board slug is one DNS label (it becomes part of a hostname).
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
#: SmartRecruiters company ids are case-sensitive path segments.
_SR_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
#: The largest feed parsed, in characters (bounds XML expansion).
MAX_FEED_CHARS = 16 * 1024 * 1024
#: Descriptions fetched per SmartRecruiters board; its list has none.
SMARTRECRUITERS_DETAIL_LIMIT = 40
SMARTRECRUITERS_PAGE = 100
SMARTRECRUITERS_MAX_PAGES = 10


class _PublicBoard:
    """One company's public feed: shared request and protocol plumbing."""

    name = ""

    def __init__(
        self, token: str, *, company: str = "", client: httpx.AsyncClient | None = None
    ) -> None:
        self._token = token.strip()
        self._company = company or self._token
        self._client = client
        self._owns_client = client is None

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return bool(self._token)

    async def supports_application(self) -> bool:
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

    async def _get(self, url: str, *, params: dict[str, Any] | None = None) -> httpx.Response:
        try:
            response = await self._http().get(url, params=params)
        except httpx.TransportError as exc:
            raise TransientError(
                f"{self.name} request failed: {exc}", details={"url": url}
            ) from exc
        if response.status_code == 429 or response.status_code >= 500:
            raise TransientError(
                f"{self.name} returned {response.status_code}",
                details={"url": url, "status": response.status_code},
            )
        if response.status_code >= 400:
            raise PermanentError(
                f"{self.name} returned {response.status_code}",
                details={"url": url, "status": response.status_code},
            )
        return response

    async def _json(self, url: str, *, params: dict[str, Any] | None = None) -> Any:
        response = await self._get(url, params=params)
        try:
            return response.json()
        except ValueError as exc:
            raise PermanentError(f"malformed {self.name} feed: not JSON") from exc

    async def get_job(self, job_url: str) -> RawJob:
        for job in await self.search(JobQuery(keywords=())):
            if job.url == job_url:
                return job
        raise PermanentError(
            f"no {self.name} posting with that URL on this board", details={"url": job_url}
        )

    async def search(self, query: JobQuery) -> list[RawJob]:  # pragma: no cover - abstract
        raise NotImplementedError


def _slug(value: str, label: str) -> str:
    slug = value.strip().lower()
    if slug and not _SLUG.match(slug):
        raise PermanentError(f"invalid {label} board slug: it must be a single DNS label")
    return slug


def _https(value: Any) -> str:
    text = value.strip() if isinstance(value, str) else ""
    return text if text.startswith("https://") and len(text) > 12 else ""


def _when(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value.replace(" UTC", "+00:00").replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _join(*parts: Any) -> str:
    return ", ".join(str(part).strip() for part in parts if isinstance(part, str) and part.strip())


class RecruiteeSource(_PublicBoard):
    """`https://<slug>.recruitee.com/api/offers/`: every published offer, with description."""

    name = "recruitee"

    def __init__(self, token: str, **kwargs: Any) -> None:
        super().__init__(_slug(token, "Recruitee"), **kwargs)

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002
        data = await self._json(f"https://{self._token}.recruitee.com/api/offers/")
        offers = data.get("offers") if isinstance(data, dict) else None
        if not isinstance(offers, list):
            raise PermanentError("malformed Recruitee feed: no offers list")
        jobs = [self._offer(offer) for offer in offers if isinstance(offer, dict)]
        return [job for job in jobs if job is not None]

    def _offer(self, offer: dict[str, Any]) -> RawJob | None:
        title = str(offer.get("title") or "").strip()
        url = _https(offer.get("careers_url"))
        if not title or not url or offer.get("status", "published") != "published":
            return None
        remote = True if offer.get("remote") is True else (False if offer.get("on_site") else None)
        place = _join(offer.get("city"), offer.get("country")) or str(offer.get("location") or "")
        description = f"{offer.get('description') or ''}\n{offer.get('requirements') or ''}"
        return RawJob(
            source=self.name,
            external_id=str(offer.get("id") or offer.get("guid") or url),
            url=url,
            title=title,
            description_html=description.strip(),
            company_raw=str(offer.get("company_name") or self._company),
            location_raw=place or None,
            remote=remote,
            posted_at=_when(offer.get("published_at")),
            employment_type=str(offer.get("employment_type_code") or "") or None,
            tags=tuple(t for t in (offer.get("department"),) if isinstance(t, str) and t),
            raw={k: offer.get(k) for k in ("id", "country_code", "remote", "hybrid", "on_site")},
        )


class BreezySource(_PublicBoard):
    """`https://<slug>.breezy.hr/json`: positions list. The feed carries no description."""

    name = "breezy"

    def __init__(self, token: str, **kwargs: Any) -> None:
        super().__init__(_slug(token, "Breezy"), **kwargs)

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002
        data = await self._json(f"https://{self._token}.breezy.hr/json")
        if not isinstance(data, list):
            raise PermanentError("malformed Breezy feed: not a list of positions")
        jobs = [self._position(item) for item in data if isinstance(item, dict)]
        return [job for job in jobs if job is not None]

    def _position(self, item: dict[str, Any]) -> RawJob | None:
        title = str(item.get("name") or "").strip()
        url = _https(item.get("url"))
        if not title or not url:
            return None
        location = item.get("location") if isinstance(item.get("location"), dict) else {}
        country = location.get("country")
        country_name = country.get("name") if isinstance(country, dict) else None
        detail = location.get("remote_details")
        mode = detail.get("value") if isinstance(detail, dict) else None
        remote = True if mode == "fully" or (location.get("is_remote") and mode is None) else None
        company = item.get("company") if isinstance(item.get("company"), dict) else {}
        kind = item.get("type") if isinstance(item.get("type"), dict) else {}
        return RawJob(
            source=self.name,
            external_id=str(item.get("id") or url),
            url=url,
            title=title,
            description_html="",
            company_raw=str(company.get("name") or self._company),
            location_raw=_join(location.get("city"), country_name) or None,
            remote=remote,
            posted_at=_when(item.get("published_date")),
            employment_type=str(kind.get("name") or "") or None,
            tags=tuple(t for t in (item.get("department"),) if isinstance(t, str) and t),
            raw={"remote_mode": mode, "is_remote": location.get("is_remote")},
        )


class PersonioSource(_PublicBoard):
    """`https://<slug>.jobs.personio.de/xml`: positions with their description sections."""

    name = "personio"

    def __init__(self, token: str, **kwargs: Any) -> None:
        super().__init__(_slug(token, "Personio"), **kwargs)

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002
        response = await self._get(f"https://{self._token}.jobs.personio.de/xml")
        text = response.text
        if len(text) > MAX_FEED_CHARS:
            raise PermanentError("malformed Personio feed: larger than the parse cap")
        try:
            root = ElementTree.fromstring(text)  # noqa: S314 - size-capped, no external entities
        except ElementTree.ParseError as exc:
            raise PermanentError("malformed Personio feed: not parseable XML") from exc
        if root.tag != "workzag-jobs":
            raise PermanentError("malformed Personio feed: unexpected root element")
        jobs = [self._position(node) for node in root.iter("position")]
        return [job for job in jobs if job is not None]

    def _position(self, node: ElementTree.Element) -> RawJob | None:
        def text(tag: str) -> str:
            found = node.find(tag)
            return html.unescape(found.text or "").strip() if found is not None else ""

        identifier, title = text("id"), text("name")
        if not identifier or not title:
            return None
        sections = [
            f"<h3>{html.escape(text_of(s, 'name'))}</h3>{text_of(s, 'value')}"
            for s in node.iter("jobDescription")
        ]
        office = text("office")
        return RawJob(
            source=self.name,
            external_id=identifier,
            url=f"https://{self._token}.jobs.personio.de/job/{identifier}",
            title=title,
            description_html="\n".join(sections),
            company_raw=text("subcompany") or self._company,
            location_raw=office or None,
            remote=None,
            posted_at=_when(text("createdAt")),
            employment_type=text("employmentType") or None,
            tags=tuple(t for t in (text("department"), text("recruitingCategory")) if t),
            raw={"office": office},
        )


def text_of(node: ElementTree.Element, tag: str) -> str:
    found = node.find(tag)
    return (found.text or "").strip() if found is not None else ""


class SmartRecruitersSource(_PublicBoard):
    """`api.smartrecruiters.com/v1/companies/<id>/postings`: a list, then a detail per posting.

    The list has no description, so the newest postings that are remote or
    unspecified get their detail fetched, up to a fixed limit; the rest keep
    an empty description and are screened on title and location only.
    """

    name = "smartrecruiters"
    _base = "https://api.smartrecruiters.com/v1/companies"

    def __init__(self, token: str, **kwargs: Any) -> None:
        if token.strip() and not _SR_ID.match(token.strip()):
            raise PermanentError("invalid SmartRecruiters company id")
        super().__init__(token, **kwargs)

    async def search(self, query: JobQuery) -> list[RawJob]:  # noqa: ARG002
        postings: list[dict[str, Any]] = []
        for page in range(SMARTRECRUITERS_MAX_PAGES):
            data = await self._json(
                f"{self._base}/{self._token}/postings",
                params={"limit": SMARTRECRUITERS_PAGE, "offset": page * SMARTRECRUITERS_PAGE},
            )
            content = data.get("content") if isinstance(data, dict) else None
            if not isinstance(content, list):
                raise PermanentError("malformed SmartRecruiters feed: no content list")
            postings.extend(p for p in content if isinstance(p, dict))
            total = data.get("totalFound") if isinstance(data, dict) else 0
            if not content or len(postings) >= (total if isinstance(total, int) else 0):
                break
        wanted = [p for p in postings if _wants_detail(p)][:SMARTRECRUITERS_DETAIL_LIMIT]
        details = await asyncio.gather(
            *(self._detail(str(p.get("id") or "")) for p in wanted), return_exceptions=True
        )
        by_id = {
            str(p.get("id")): d for p, d in zip(wanted, details, strict=True) if isinstance(d, dict)
        }
        jobs = [self._posting(p, by_id.get(str(p.get("id")))) for p in postings]
        return [job for job in jobs if job is not None]

    async def _detail(self, posting_id: str) -> dict[str, Any] | None:
        if not posting_id:
            return None
        data = await self._json(f"{self._base}/{self._token}/postings/{posting_id}")
        return data if isinstance(data, dict) else None

    def _posting(self, item: dict[str, Any], detail: dict[str, Any] | None) -> RawJob | None:
        identifier, title = str(item.get("id") or ""), str(item.get("name") or "").strip()
        if not identifier or not title:
            return None
        location = item.get("location") if isinstance(item.get("location"), dict) else {}
        sections = {}
        if detail:
            ad = detail.get("jobAd") if isinstance(detail.get("jobAd"), dict) else {}
            sections = ad.get("sections") if isinstance(ad.get("sections"), dict) else {}
        body = "\n".join(str(s.get("text") or "") for s in sections.values() if isinstance(s, dict))
        url = _https((detail or {}).get("postingUrl")) or (
            f"https://jobs.smartrecruiters.com/{self._token}/{identifier}"
        )
        company = item.get("company") if isinstance(item.get("company"), dict) else {}
        kind = item.get("typeOfEmployment")
        return RawJob(
            source=self.name,
            external_id=identifier,
            url=url,
            title=title,
            description_html=body,
            company_raw=str(company.get("name") or self._company),
            location_raw=str(location.get("fullLocation") or "") or None,
            remote=True if location.get("remote") is True else None,
            posted_at=_when(item.get("releasedDate")),
            employment_type=str(kind.get("label")) if isinstance(kind, dict) else None,
            raw={"country": location.get("country"), "hybrid": location.get("hybrid")},
        )


def _wants_detail(item: dict[str, Any]) -> bool:
    location = item.get("location") if isinstance(item.get("location"), dict) else {}
    return location.get("remote") is True


SMALL_BOARD_SOURCES: dict[str, Callable[..., _PublicBoard]] = {
    "recruitee": RecruiteeSource,
    "breezy": BreezySource,
    "personio": PersonioSource,
    "smartrecruiters": SmartRecruitersSource,
}

__all__ = [
    "SMALL_BOARD_SOURCES",
    "BreezySource",
    "PersonioSource",
    "RecruiteeSource",
    "SmartRecruitersSource",
]
