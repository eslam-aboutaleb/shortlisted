"""The generic career-page source: a user-pasted URL.

The fallback for any job page no specific adapter
claims. It extracts what it can — JSON-LD `JobPosting`
when the page carries it, `<title>` and `og:site_name`
when it does not — and preserves the raw HTML for
auditability. It has no search endpoint: a generic
page is one URL, not a corpus.

The fetch is egress-policed. The URL is pasted by the
candidate, so it is not subject to a per-run allow-list
the way a browser navigation is; what is refused is the
network an application must never reach - the cloud
metadata address, loopback, RFC1918 and link-local -
including through a redirect, which is a server-side
instruction the candidate never gave.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from app.domain.common.errors import BlockedError, PermanentError, TransientError
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.browser.routes import _classify_host
from app.infrastructure.sources.client import build_source_client

#: JSON-LD blocks: `<script type="application/ld+json">…</script>`.
_JSON_LD_PATTERN = re.compile(
    r"""<script[^>]*type=["']application/ld\+json["'][^>]*>
        (.*?)
        </script>""",
    re.DOTALL | re.IGNORECASE | re.VERBOSE,
)

_TITLE_PATTERN = re.compile(r"<title[^>]*>(.*?)</title>", re.DOTALL | re.IGNORECASE)
_OG_TITLE_PATTERN = re.compile(
    r"<meta[^>]+property=[\"']og:title[\"'][^>]+content=[\"']([^\"']*)[\"']", re.IGNORECASE
)
_OG_SITE_PATTERN = re.compile(
    r"""<meta[^>]*property=["']og:site_name["'][^>]*content=["'](.*?)["']""",
    re.IGNORECASE,
)

#: Host names that mean loopback, refused by name because the address they
#: resolve to is. A name that is not here and is not an IP is a name, and the
#: browser's egress policy is what decides about those.
_LOOPBACK_NAMES = frozenset({"localhost", "ip6-localhost", "ip6-loopback"})

#: A redirect chain is a server's instruction, so it is followed at most this
#: far. One extravagant `Location` chain must not turn into an open-ended
#: fetch loop.
_MAX_REDIRECTS = 5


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
            # Redirects are left to `_fetch`, so that every hop is checked
            # before it is requested rather than after it has arrived.
            self._client = build_source_client(follow_redirects=False)
            self._owns_client = True
        return self._client

    async def _fetch(self, job_url: str) -> str:
        url = job_url
        for _attempt in range(_MAX_REDIRECTS + 1):
            _require_public_egress(url)
            response = await self._request(url)
            target = _redirect_target(response, url)
            if target is None:
                # An injected client told to follow redirects itself has
                # already made the hops by now, so the chain it followed is
                # re-checked on the way out rather than trusted.
                _require_public_egress(str(response.url))
                return self._body(response, url)
            url = target
        raise PermanentError(
            f"job page redirected more than {_MAX_REDIRECTS} times",
            details={"url": job_url},
        )

    async def _request(self, url: str) -> httpx.Response:
        try:
            return await self._http().get(url)
        except httpx.TransportError as exc:
            raise TransientError(
                f"job page request failed: {exc}",
                details={"url": url},
            ) from exc

    def _body(self, response: httpx.Response, url: str) -> str:
        if response.status_code >= 500:
            raise TransientError(
                f"job page returned {response.status_code}",
                details={"url": url, "status": response.status_code},
            )
        if response.status_code >= 400:
            raise PermanentError(
                f"job page returned {response.status_code}",
                details={"url": url, "status": response.status_code},
            )
        return response.text


def _require_public_egress(url: str) -> None:
    """Refuse a URL the browser's egress policy would refuse.

    The generic source is defence-in-depth rather than the consent model: the
    candidate pasted the URL, so there is no allow-list to consult. What is
    still refused is the network this application itself lives in - the cloud
    metadata address that hands out credentials, loopback where Postgres and
    Redis run, RFC1918 and link-local space - because a job posting is a
    remote page and nothing a job page needs is on any of those.
    """
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
    except ValueError as exc:
        raise PermanentError(
            "unsupported job URL: the host could not be read",
            details={"url": url},
        ) from exc

    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise PermanentError(
            "unsupported job URL: only http(s) pages can be fetched",
            details={"url": url},
        )
    if not host:
        raise PermanentError(
            "unsupported job URL: the URL has no host",
            details={"url": url},
        )
    if host in _LOOPBACK_NAMES:
        raise BlockedError(
            f"refused by egress policy: {host} is a loopback host",
            details={"url": url, "host": host},
            rule="egress_loopback",
        )
    reason, detail = _classify_host(host)
    if reason is not None:
        raise BlockedError(
            f"refused by egress policy: {detail}",
            details={"url": url, "host": host},
            rule=f"egress_{reason.value}",
        )


def _redirect_target(response: httpx.Response, current: str) -> str | None:
    """The next URL in a redirect chain, or None when the page is final.

    A `Location` is resolved against the URL it came from, so a relative
    redirect stays on the host that sent it.
    """
    if not response.is_redirect:
        return None
    location = response.headers.get("location")
    return None if not location else urljoin(current, location)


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


_APPLICATION_TITLE = re.compile(
    r"^(?:job\s+application\s+for|apply\s+(?:for|to))\s+(?P<title>.+?)\s+(?:at|@)\s+(?P<company>.+)$",
    re.IGNORECASE,
)
_PLAIN_AT_TITLE = re.compile(r"^(?P<title>.+?)\s+(?:at|@)\s+(?P<company>[^|\-]+)$", re.IGNORECASE)
_BOARD_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com")


def _split_title(raw_title: str) -> tuple[str, str]:
    """``(job title, company)`` from a page title like "Job Application for X at Y"."""
    cleaned = re.sub(r"\s+", " ", raw_title).strip()
    for pattern in (_APPLICATION_TITLE, _PLAIN_AT_TITLE):
        match = pattern.match(cleaned)
        if match:
            return match.group("title").strip(), match.group("company").strip()
    return cleaned, ""


def _company_from_board_url(job_url: str) -> str:
    """The employer slug of a known job-board URL, the last resort for a company name."""
    parts = urlparse(job_url)
    host = (parts.hostname or "").lower()
    if not any(host == board or host.endswith("." + board) for board in _BOARD_HOSTS):
        return ""
    segment = next((piece for piece in parts.path.split("/") if piece), "")
    return segment.replace("-", " ").replace("_", " ").strip().title()


def _job_from_heuristics(html: str, job_url: str) -> RawJob:
    page_title = _TITLE_PATTERN.search(html)
    og_title = _OG_TITLE_PATTERN.search(html)
    raw_title = _strip_tags(og_title.group(1)) if og_title else ""
    if not raw_title and page_title:
        raw_title = _strip_tags(page_title.group(1))
    title, company_from_title = _split_title(raw_title)
    site = _OG_SITE_PATTERN.search(html)
    company = (
        (site.group(1) if site else "") or company_from_title or _company_from_board_url(job_url)
    )
    return RawJob(
        source="generic",
        external_id=job_url,
        url=job_url,
        title=title,
        description_html=html,
        company_raw=company,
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
