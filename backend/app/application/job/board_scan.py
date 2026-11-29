"""Find the public job boards worth searching, without a paid search key.

A job board of Ashby, Greenhouse, Lever or Workable is a public JSON feed named
by one slug in the board's URL. The slugs of many companies are listed for free
in the Common Crawl URL index. This module turns those URLs into slugs and
ranks the boards by how many of their open roles suit a remote candidate, so
the search reads the boards that matter and not a list somebody typed once.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

from app.application.job.discovery_loop import open_to_remote_candidate
from app.domain.ports import RawJob

ATS_HOSTS: dict[str, tuple[str, ...]] = {
    "ashby": ("jobs.ashbyhq.com",),
    "greenhouse": ("boards.greenhouse.io", "job-boards.greenhouse.io"),
    "lever": ("jobs.lever.co",),
    "workable": ("apply.workable.com",),
}

#: Path words that are pages of a board, not a company slug.
NOT_SLUGS = frozenset(
    {"robots.txt", "api", "embed", "static", "assets", "favicon.ico", "sitemap.xml", "jobs"}
)
_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")

#: Title words of the roles the candidate looks for.
ROLE_WORDS = (
    "python",
    "machine learning",
    "ml engineer",
    "ai engineer",
    "applied ai",
    "llm",
    "data scientist",
    "genai",
    "nlp",
    "backend",
    "software engineer",
)


def slugs_from_urls(ats: str, urls: Iterable[str]) -> list[str]:
    """The distinct company slugs the URLs name, in first-seen order."""
    hosts = ATS_HOSTS[ats]
    found: dict[str, None] = {}
    for url in urls:
        parsed = urlparse(url.strip())
        if (parsed.hostname or "").lower() not in hosts:
            continue
        first = unquote(parsed.path.strip("/").split("/")[0]).strip().lower()
        if first in NOT_SLUGS or not _SLUG.match(first):
            continue
        found[first] = None
    return list(found)


def suits_remote_candidate(job: RawJob) -> bool:
    """A role of the wanted kind that a remote candidate can take."""
    title = job.title.lower()
    if not any(word in title for word in ROLE_WORDS):
        return False
    places = [part.strip() for part in re.split(r"[·,;|/]", job.location_raw or "") if part.strip()]
    kind = {True: "REMOTE", False: "ONSITE"}.get(job.remote, "UNKNOWN")
    return open_to_remote_candidate(
        {
            "remote_type": kind,
            "location": places,
            "description": job.description_html or "",
        }
    )


@dataclass(frozen=True, slots=True)
class BoardScore:
    ats: str
    slug: str
    open_roles: int
    suitable: int


def score_board(ats: str, slug: str, jobs: Sequence[RawJob]) -> BoardScore:
    return BoardScore(ats, slug, len(jobs), sum(1 for job in jobs if suits_remote_candidate(job)))


def best_boards(scores: Iterable[BoardScore], *, keep: int) -> list[BoardScore]:
    """The boards with the most suitable roles; boards with none are left out."""
    useful = [score for score in scores if score.suitable > 0]
    useful.sort(key=lambda s: (-s.suitable, -s.open_roles, s.ats, s.slug))
    return useful[: max(0, keep)]
