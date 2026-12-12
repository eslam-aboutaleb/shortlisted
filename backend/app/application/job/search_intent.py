"""Typed requested search constraints, kept distinct from saved preferences."""

from dataclasses import replace
from typing import Any

from app.domain.job_search.preferences import SearchPreferences

_TERMS = {
    "type": "array",
    "maxItems": 20,
    "items": {"type": "string", "minLength": 1, "maxLength": 100},
}
SEARCH_FIELDS: dict[str, dict[str, Any]] = {
    "roles": {**_TERMS, "minItems": 1},
    "locations": _TERMS,
    "technologies": _TERMS,
    "remote_scope": {"enum": ["global", "country", "region", "site_only", "unknown"]},
    "workplace_types": {
        "type": "array",
        "maxItems": 3,
        "items": {"type": "string", "enum": ["REMOTE", "HYBRID", "ONSITE"]},
    },
    "include_worldwide_remote": {"type": "boolean"},
    "eligibility_policy": {"enum": ["STRICT_VERIFIED", "ALLOW_UNKNOWN_FOR_REVIEW"]},
    "eligibility_country": {"type": "string", "pattern": "^[A-Z]{2}$"},
}


def search_preferences(
    saved: SearchPreferences, *, query: str, criteria: dict[str, Any]
) -> SearchPreferences:
    """Only named search dimensions can override the saved snapshot.

    This boundary cannot clear exclusions, grant authority, change limits, or
    invent a salary currency/period from a number in prose.
    """
    return replace(
        saved,
        included_roles=tuple(criteria.get("roles", (query,))),
        locations=tuple(criteria.get("locations", saved.locations)),
        remote_scope=criteria.get("remote_scope", saved.remote_scope),
        eligibility_country=criteria.get("eligibility_country", saved.eligibility_country),
        technologies=tuple(criteria.get("technologies", saved.technologies)),
        workplace_types=tuple(criteria.get("workplace_types", saved.workplace_types)),
        include_worldwide_remote=criteria.get(
            "include_worldwide_remote", saved.include_worldwide_remote
        ),
        eligibility_policy=criteria.get("eligibility_policy", saved.eligibility_policy),
    )


def requested_criteria(criteria: dict[str, Any]) -> dict[str, Any]:
    """An omitted dimension is explicitly unknown, rather than a model guess."""
    result = {key: criteria.get(key) for key in SEARCH_FIELDS}
    result["salary_minimum"] = None
    result["personal_work_authorization"] = None
    result["unknown_fields"] = [key for key, value in result.items() if value is None]
    return result
