"""Job fingerprints (spec §13, §3.4).

The primary fingerprint is a hash over the normalized company,
the normalized title and the canonical URL. Canonicalization
removes everything that is not identity: tracking parameters,
fragment, trailing slashes, host case. Two postings that differ
only in tracking or case are the same job.

When a posting has no URL, weaker fallbacks apply: the
external id, then the day the posting was published. Fallbacks
are ordered strongest-first so a dedup pass can match on any
of them.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.domain.common.text_norm import DEFAULT_NORMALIZER, stable_hash
from app.domain.job.company import company_key

#: Query parameters that carry no identity: tracking and session ids.
TRACKING_PARAMS: Final[frozenset[str]] = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "fbclid",
        "gclid",
        "gclsrc",
        "ref",
        "source",
        "mc_cid",
        "mc_eid",
    }
)


def canonicalize_url(url: str) -> str:
    """The identity form of a URL.

    Tracking parameters are dropped, the remaining query is
    sorted, the host and scheme are lower-cased, trailing
    slashes and the fragment are removed. A URL without a
    scheme is treated as HTTPS.
    """
    # Strip only ASCII whitespace: the default `str.strip()`
    # also removes Unicode whitespace (e.g. U+0085 NEL,
    # NBSP), and a URL may legitimately end in such a
    # character. Stripping it would change the URL's identity
    # - the clean URL would lose its last path character
    # while the same URL with tracking parameters appended
    # (ending in a non-whitespace character) would keep it,
    # breaking the "tracking params never matter" property.
    text = url.strip(" \t\n\r\v\f")
    if "://" not in text:
        text = f"https://{text}"
    parsed = urlsplit(text)
    params = sorted(
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in TRACKING_PARAMS
    )
    return urlunsplit(
        (
            parsed.scheme.lower(),
            (parsed.netloc or "").lower(),
            parsed.path.rstrip("/"),
            urlencode(params),
            "",
        )
    )


def _title_key(title: str) -> str:
    """The comparable form of a title (spec §3.4).

    Delegates to the canonical normalizer rather than folding the string
    here, so a composed title, a decomposed spelling of the same title
    (a letter plus its combining accent) and a full-width spelling all
    produce one key. Folding locally kept each of those a distinct key,
    which under-merged the same posting across two sources.
    """
    return DEFAULT_NORMALIZER.normalize_key(title)


def _location_key(location: str | None) -> str:
    if not location or not location.strip():
        return ""
    return DEFAULT_NORMALIZER.normalize_key(location)


def _posted_at_bucket(posted_at: datetime | None) -> str:
    """The UTC calendar day, so near-identical postings bucket together."""
    if posted_at is None:
        return "unknown"
    return posted_at.astimezone(UTC).date().isoformat()


class JobFingerprint:
    """Candidate fingerprints for one posting (spec §3.4.1-3.4.2).

    Fingerprints are pure functions of the normalized fields, so
    the same posting always yields the same fingerprints no matter
    which source delivered it.
    """

    @classmethod
    def primary(cls, *, company: str, title: str, url: str) -> str:
        """sha256 over normalized company, title and canonical URL."""
        return stable_hash(
            company_key(company),
            _title_key(title),
            canonicalize_url(url),
        )

    @classmethod
    def by_external_id(
        cls,
        *,
        company: str,
        title: str,
        location: str | None,
        external_id: str,
    ) -> str:
        """Fallback when no URL is known: (company, title, location, id)."""
        return stable_hash(
            company_key(company),
            _title_key(title),
            _location_key(location),
            external_id.strip(),
        )

    @classmethod
    def by_posted_at(
        cls,
        *,
        company: str,
        title: str,
        posted_at: datetime | None,
    ) -> str:
        """Fallback when neither URL nor external id is known."""
        return stable_hash(
            company_key(company),
            _title_key(title),
            _posted_at_bucket(posted_at),
        )

    @classmethod
    def compute(
        cls,
        *,
        company: str,
        title: str,
        url: str | None,
        location: str | None,
        external_id: str,
        posted_at: datetime | None,
    ) -> str:
        """The strongest fingerprint the posting supports."""
        if url and url.strip():
            return cls.primary(company=company, title=title, url=url)
        if external_id and external_id.strip():
            return cls.by_external_id(
                company=company,
                title=title,
                location=location,
                external_id=external_id,
            )
        return cls.by_posted_at(company=company, title=title, posted_at=posted_at)

    @classmethod
    def candidates(
        cls,
        *,
        company: str,
        title: str,
        url: str | None,
        location: str | None,
        external_id: str,
        posted_at: datetime | None,
    ) -> tuple[str, ...]:
        """Every applicable fingerprint, strongest first."""
        results: list[str] = []
        if url and url.strip():
            results.append(cls.primary(company=company, title=title, url=url))
        if external_id and external_id.strip():
            results.append(
                cls.by_external_id(
                    company=company,
                    title=title,
                    location=location,
                    external_id=external_id,
                )
            )
        results.append(cls.by_posted_at(company=company, title=title, posted_at=posted_at))
        return tuple(results)


__all__ = [
    "TRACKING_PARAMS",
    "JobFingerprint",
    "canonicalize_url",
]
