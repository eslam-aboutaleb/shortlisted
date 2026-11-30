"""Read a stored CV profile into the roles and technologies a search needs.

Discovery mode is a search where the candidate did not type a role: they sent
a CV, the profile worker read it, and the tool has to work out what they are
for. That answer is already in the profile, so nothing here guesses: the role
titles come from the experience the CV states, and the technologies come from
the skills taxonomy, in the order the profile stores them (languages and ML
first, because that is what the buckets mean).

A title the role families do not know is dropped rather than turned into a
keyword, and the skills are limited to the ones the search already knows how
to expand, so a profile full of tool names cannot turn every engineering
posting into a match. With an empty profile the result is empty, which the
search reads as "nothing stated, filter nothing".
"""

from __future__ import annotations

from typing import Final

from app.application.job.search_matrix import GENERAL_FAMILY, ROLE_FAMILIES, _family_for
from app.application.matching.role_relevance import (
    TECHNOLOGY_RELATED_ROLE_WORDS,
    QueryRelevance,
)
from app.domain.candidate.profile import CandidateProfile

#: Technologies the search can expand into neighbouring roles: the curated
#: technology map plus every family keyword the shared role families list.
KNOWN_TECHNOLOGIES: Final[frozenset[str]] = frozenset(TECHNOLOGY_RELATED_ROLE_WORDS) | frozenset(
    keyword for keywords in ROLE_FAMILIES.values() for keyword in keywords
)

#: How many technologies one profile may contribute. A CV lists dozens of
#: tools; the search only needs the ones that name what the person does.
MAX_TECHNOLOGIES: Final[int] = 12


def query_from_profile(profile: CandidateProfile) -> QueryRelevance:
    """The roles and technologies a stored profile stands for."""
    roles = tuple(
        title.strip()
        for title in (entry.title for entry in profile.experience)
        if title.strip() and _family_for(title) != GENERAL_FAMILY
    )
    technologies: list[str] = []
    for skill in _skills_in_order(profile):
        normalized = skill.strip().casefold()
        if not normalized or normalized in technologies:
            continue
        if normalized not in KNOWN_TECHNOLOGIES:
            continue
        technologies.append(normalized)
        if len(technologies) == MAX_TECHNOLOGIES:
            break
    return QueryRelevance.build(roles=roles, technologies=tuple(technologies))


def _skills_in_order(profile: CandidateProfile) -> tuple[str, ...]:
    """The profile's skills, languages and ML first, then the rest."""
    skills = profile.technical_skills
    return (*skills.programming_ml, *skills.domain_expertise, *skills.software_tools)
