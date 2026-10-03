"""The generic career-page source: a user-pasted URL.

The fallback for any job page no specific adapter
claims. It extracts what it can — JSON-LD `JobPosting`
when the page carries it, `<title>` and `og:site_name`
when it does not — and preserves the raw HTML for
auditability. It has no search endpoint: a generic
page is one URL, not a corpus.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import httpx

from app.domain.common.errors import PermanentError, TransientError
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.sources.client import build_source_client

#: JSON-LD blocks: `<script type="application/ld+json">…</script>`.
_JSON_LD_PATTERN = re.compile(
    r"""<script[^>]*type=["']application/ld\+json["'][^>]*>
        (.*?)
        </script>""",
    re.DOTALL | re.IGNORECASE | re.VERBOSE,
)

_TITLE_PATTERN = re.compile(r"<title[^>]*>(.*?)</title>", re.DOTALL | re.IGNORECASE)
_OG_SITE_PATTERN = re.compile(
    r"""<meta[^>]*property=["']og:site_name["'][^>]*content=["'](.*?)["']""",
    re.IGNORECASE,
)


class GenericSource:
    """Any job page the user pastes in."""

    name = "generic"

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client = client
        self._owns_client = client is None

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return True

    async def search(
        self,
        query: JobQuery,  # noqa: ARG002 - the Protocol signature
    ) -> list[RawJob]:
        """A generic page is one URL, not a corpus."""
        raise PermanentError(
            "the generic source has no search endpoint; paste a job URL",
        )

    async def get_job(self, job_url: str) -> RawJob:
        """Fetch one job page and extract its metadata."""
        if not _is_http_url(job_url):
            raise PermanentError(
                "unsupported job URL: only http(s) pages can be fetched",
                details={"url": job_url},
            )
        html = await self._fetch(job_url)
        return _job_from_page(html, job_url)

    async def supports_application(self) -> bool:
        """An arbitrary page's application flow is unknown."""
        return False

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = build_source_client()
            self._owns_client = True
        return self._client

    async def _fetch(self, job_url: str) -> str:
        try:
            response = await self._http().get(job_url)
        except httpx.TransportError as exc:
            raise TransientError(
                f"job page request failed: {exc}",
                details={"url": job_url},
            ) from exc
        if response.status_code >= 500:
            raise TransientError(
                f"job page returned {response.status_code}",
                details={"url": job_url, "status": response.status_code},
            )
        if response.status_code >= 400:
            raise PermanentError(
                f"job page returned {response.status_code}",
                details={"url": job_url, "status": response.status_code},
            )
        return response.text


def _is_http_url(url: str) -> bool:
    return url.startswith("http://") or url.startswith("https://")


def _job_from_page(html: str, job_url: str) -> RawJob:
    posting = _json_ld_job_posting(html)
    if posting is not None:
        return _job_from_json_ld(posting, html, job_url)
    return _job_from_heuristics(html, job_url)


def _json_ld_job_posting(html: str) -> dict[str, Any] | None:
    for match in _JSON_LD_PATTERN.finditer(html):
        try:
            payload = json.loads(match.group(1))
        except ValueError:
            continue
        candidate = payload
        if isinstance(payload, dict) and isinstance(payload.get("@graph"), list):
            for entry in payload["@graph"]:
                if isinstance(entry, dict) and entry.get("@type") == "JobPosting":
                    candidate = entry
                    break
        if isinstance(candidate, dict) and candidate.get("@type") == "JobPosting":
            return candidate
    return None


def _job_from_json_ld(posting: dict[str, Any], html: str, job_url: str) -> RawJob:
    organization = posting.get("hiringOrganization")
    company = organization.get("name") if isinstance(organization, dict) else None
    location = posting.get("jobLocation")
    location_raw = _location_from_json_ld(location)
    return RawJob(
        source="generic",
        external_id=job_url,
        url=job_url,
        title=str(posting.get("title") or ""),
        description_html=str(posting.get("description") or ""),
        company_raw=str(company) if company else "",
        location_raw=location_raw,
        posted_at=_datetime(posting.get("datePosted")),
        employment_type=_employment_type(posting.get("employmentType")),
        tags=_tags(posting.get("skills")),
        raw={"html": html, "json_ld": posting},
    )


def _job_from_heuristics(html: str, job_url: str) -> RawJob:
    title = _TITLE_PATTERN.search(html)
    company = _OG_SITE_PATTERN.search(html)
    return RawJob(
        source="generic",
        external_id=job_url,
        url=job_url,
        title=_strip_tags(title.group(1)) if title else "",
        description_html=html,
        company_raw=company.group(1) if company else "",
        raw={"html": html},
    )


def _location_from_json_ld(location: Any) -> str | None:
    if isinstance(location, str):
        return location
    if isinstance(location, dict):
        address = location.get("address")
        if isinstance(address, dict):
            parts = [
                address.get("addressLocality"),
                address.get("addressRegion"),
                address.get("addressCountry"),
            ]
            return ", ".join(str(part) for part in parts if part) or None
        if isinstance(address, str):
            return address
    return None


def _employment_type(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value:
        return str(value[0])
    return None


def _tags(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,) if value else ()
    if isinstance(value, list):
        return tuple(str(tag) for tag in value if tag)
    return ()


def _datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _strip_tags(value: str) -> str:
    return re.sub(r"<[^>]+>", "", value).strip()


__all__ = ["GenericSource"]
