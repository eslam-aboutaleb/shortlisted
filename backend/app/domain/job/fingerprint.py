"""Job fingerprints (spec §13, §3.4).

The primary fingerprint is the canonical job key (Plan 26): a
hash over the canonical company key (suffix-stripped,
alias-resolved), the canonical title key (folded, capped at 80
characters) and the canonical URL. Canonicalization removes
everything that is not identity: tracking parameters, fragment,
trailing slashes, host case, legal wrappers and employer
aliases. Two postings that differ only in tracking, case or
spelling are the same job.

When a posting has no URL, weaker fallbacks apply: the
external id, then the day the posting was published. Fallbacks
are ordered strongest-first so a dedup pass can match on any
of them.
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.domain.common.text_norm import DEFAULT_NORMALIZER, stable_hash
from app.domain.job.canonical_keys import (
    TRACKING_PARAMS,
    canonical_url_key,
    job_key,
)
from app.domain.job.company import company_key


def canonicalize_url(url: str) -> str:
    """The identity form of a URL.

    Delegates to `canonical_keys.canonical_url_key`, which owns
    the canonicalization rules; kept here so existing imports
    keep working.
    """
    return canonical_url_key(url)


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
        """The canonical job key (Plan 26).

        SHA-256 over the canonical company key (suffix-stripped,
        alias-resolved), the canonical title key (folded, capped
        at 80 characters) and the canonical URL.
        """
        return job_key(company=company, title=title, url=url)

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
