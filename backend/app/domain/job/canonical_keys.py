"""Canonical job keys (Plan 26): the identity of a posting.

A posting's identity is three canonical keys hashed together:
the company name folded through recursive suffix stripping and
the alias registry, the title folded and capped at 80
characters with a hash tail, and the canonical URL. Everything
that is not identity - legal wrappers, business descriptors,
tracking parameters, case, spelling - is projected away, so
the same posting delivered by two sources produces one key
while two different postings never collide.

`canonical_company_key` follows `company_key` in
`app.domain.job.company` (the two-tier stripper used by
matching) as its reference, with a flatter suffix list and the
static alias registry from `config/company_aliases.json`
layered on top: "Google" and "Alphabet" are one employer here.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.domain.common.text_norm import DEFAULT_NORMALIZER, stable_hash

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

#: Corporate wrappers and business descriptors that carry no
#: identity for the canonical key. Unlike the two-tier stripper
#: in `app.domain.job.company`, this list is flat: every token
#: is stripped from the tail, repeatedly, so "Acme Digital
#: Systems" and "Acme" share one key.
_CANONICAL_COMPANY_SUFFIXES: Final[frozenset[str]] = frozenset(
    {
        "inc",
        "ltd",
        "llc",
        "gmbh",
        "corp",
        "co",
        "company",
        "group",
        "holdings",
        "technologies",
        "labs",
        "software",
        "solutions",
        "services",
        "systems",
        "digital",
    }
)

#: A title longer than this is capped, with a hash tail that
#: keeps the key collision-resistant: two long titles sharing
#: a prefix must still be two keys.
_TITLE_KEY_MAX_LENGTH: Final[int] = 80

#: `<repo>/backend/app/domain/job/canonical_keys.py` ->
#: `<repo>/backend/app/config/company_aliases.json`.
_DEFAULT_ALIASES_PATH: Final[Path] = (
    Path(__file__).resolve().parents[2] / "config" / "company_aliases.json"
)

#: Process-wide cache of the default alias registry.
_alias_cache: dict[str, str] | None = None


def canonical_url_key(url: str) -> str:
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


def _canonical_company_tokens(name: str) -> str:
    """Fold a company name and strip canonical suffixes from the tail.

    NFKC + casefold (via the canonical normalizer) first, then
    the trailing suffix tokens are dropped repeatedly - "Acme
    Inc. Ltd" reduces to "Acme" - and what remains is joined
    without whitespace, which makes it safe as a hash input
    and as an alias registry key.
    """
    tokens = DEFAULT_NORMALIZER.normalize(name).split()
    while tokens and tokens[-1] in _CANONICAL_COMPANY_SUFFIXES:
        tokens.pop()
    return "".join(tokens)


def load_company_aliases(path: Path | None = None) -> dict[str, str]:
    """The company alias registry from `config/company_aliases.json`.

    Keys and values are folded with the same canonical folding
    the lookup uses, so a registry entry may be written in any
    spelling ("Google LLC" -> "Alphabet Inc."). The default
    registry is loaded once per process; a custom `path` is
    always read fresh.
    """
    global _alias_cache
    if path is None and _alias_cache is not None:
        return dict(_alias_cache)
    source = path if path is not None else _DEFAULT_ALIASES_PATH
    raw: dict[str, str] = json.loads(source.read_text(encoding="utf-8"))
    aliases = {
        _canonical_company_tokens(alias): _canonical_company_tokens(canonical)
        for alias, canonical in raw.items()
    }
    if path is None:
        _alias_cache = aliases
    return dict(aliases)


def canonical_company_key(name: str) -> str:
    """The canonical dedup key for a company name.

    Fold, strip the trailing suffix tokens, resolve the alias
    registry (cycle-safe, so a malformed registry cannot loop),
    and normalise to the key form. "Acme Inc.", "ACME" and
    "Acme Digital Systems" are one employer; "Google" resolves
    to "alphabet".
    """
    key = _canonical_company_tokens(name)
    aliases = load_company_aliases()
    seen: set[str] = set()
    while key in aliases and key not in seen:
        seen.add(key)
        key = aliases[key]
    return DEFAULT_NORMALIZER.normalize_key(key)


def canonical_title_key(title: str) -> str:
    """The canonical dedup key for a job title.

    The normalised key, capped at 80 characters: a longer title
    is truncated to 80 characters plus "_" and the first 8 hex
    digits of the SHA-256 of the full key, so two long titles
    that share a prefix still produce two different keys.
    """
    normalized = DEFAULT_NORMALIZER.normalize_key(title)
    if len(normalized) <= _TITLE_KEY_MAX_LENGTH:
        return normalized
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:8]
    return f"{normalized[:_TITLE_KEY_MAX_LENGTH]}_{digest}"


#: Gender markers some boards append to a title: "(m/f/d)", "(all genders)", "(w/m/x)".
_GENDER_TAG: Final[re.Pattern[str]] = re.compile(
    r"\(\s*(?:all\s+genders?|[mwfdxh](?:\s*[/|,]\s*[mwfdxh]+)+)\s*\)", re.IGNORECASE
)

#: Platforms that serve the employer's own posting, best first. A posting read from
#: one of these beats the same role seen through an aggregator.
_DIRECT_SOURCES: Final[tuple[str, ...]] = (
    "greenhouse",
    "lever",
    "ashby",
    "workable",
    "smartrecruiters",
    "recruitee",
    "personio",
    "bamboohr",
    "teamtailor",
    "breezy",
)


def source_rank(source: str) -> int:
    """How much to trust a source's copy of a posting; lower is better.

    The employer's own board comes first (its description and apply link are the
    real ones), then the remote-job boards, then the general aggregators.
    """
    name = source.strip().lower()
    if name in _DIRECT_SOURCES:
        return 0 if name != "breezy" else 1  # Breezy's feed has no description
    if name in {"remoteok", "remotive", "himalayas", "weworkremotely"}:
        return 2
    if name in {"arbeitnow", "wuzzuf", "bayt"}:
        return 3
    return 4


def canonical_role_key(company: str, title: str, remote_type: str, place: str) -> str:
    """The identity of a role across sources: same company, title, work mode and place.

    The posting's URL is left out on purpose: the same role on the employer's board
    and on an aggregator has two URLs and is still one role. Gender markers in the
    title are dropped. A different place or work mode is a different role.
    """
    return stable_hash(
        canonical_company_key(company),
        canonical_title_key(_GENDER_TAG.sub("", title)),
        remote_type.strip().lower(),
        DEFAULT_NORMALIZER.normalize_key(place),
    )


def job_key(company: str, title: str, url: str) -> str:
    """The canonical key of one posting.

    SHA-256 over the three canonical keys, NUL-separated so the
    parts cannot blur together.
    """
    return stable_hash(
        canonical_company_key(company),
        canonical_title_key(title),
        canonical_url_key(url),
    )


def job_key_audit(existing_fingerprints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Audit existing fingerprints against the canonical job key.

    Each input record (a posting with at least `company`, `title`
    and `url` fields) is copied and extended with its three
    canonical keys, the computed `job_key`, how many records
    share that key (`occurrences`) and whether it is part of a
    duplicate group (`duplicate`). Records sharing a `job_key`
    are the same posting under the canonical scheme and dedup
    to one.
    """
    rows: list[dict[str, Any]] = []
    occurrences: dict[str, int] = {}
    for record in existing_fingerprints:
        company_key = canonical_company_key(str(record.get("company") or ""))
        title_key = canonical_title_key(str(record.get("title") or ""))
        url_key = canonical_url_key(str(record.get("url") or ""))
        key = stable_hash(company_key, title_key, url_key)
        row: dict[str, Any] = dict(record)
        row.update(
            company_key=company_key,
            title_key=title_key,
            url_key=url_key,
            job_key=key,
        )
        occurrences[key] = occurrences.get(key, 0) + 1
        rows.append(row)
    for row in rows:
        count = occurrences[row["job_key"]]
        row["occurrences"] = count
        row["duplicate"] = count > 1
    return rows


__all__ = [
    "TRACKING_PARAMS",
    "canonical_company_key",
    "canonical_role_key",
    "canonical_title_key",
    "canonical_url_key",
    "job_key",
    "job_key_audit",
    "load_company_aliases",
    "source_rank",
]
