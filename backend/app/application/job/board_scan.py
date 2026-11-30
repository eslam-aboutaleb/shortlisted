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


@dataclass(frozen=True, slots=True)
class BoardFit:
    """What "suits the candidate" means for a board scan: the candidate's own choices.

    All empty, the default, means every role suits: the scan filters nothing
    the candidate did not ask it to filter. `roles` are title words (the
    candidate's target roles), `country` the residence country they chose to
    be matched against, `remote_only` their choice to see remote roles only.
    """

    roles: tuple[str, ...] = ()
    country: str | None = None
    remote_only: bool = False


NO_CHOICES = BoardFit()

#: How a feed's own remote flag reads to the candidate's remote choice.
_REMOTE_KINDS: dict[bool | None, str] = {True: "REMOTE", False: "ONSITE", None: "UNKNOWN"}


def fit_from_args(argv: Sequence[str]) -> tuple[BoardFit, list[str]]:
    """The candidate's own choices from a command line, and the arguments left over.

    `--roles python,machine learning`, `--country EG` and `--remote-only` are
    the only flags. Without them every role suits.
    """
    roles: tuple[str, ...] = ()
    country: str | None = None
    remote_only = False
    rest: list[str] = []
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--roles" and args:
            roles = tuple(part.strip() for part in args.pop(0).split(",") if part.strip())
        elif arg == "--country" and args:
            country = args.pop(0).strip().upper() or None
        elif arg == "--remote-only":
            remote_only = True
        else:
            rest.append(arg)
    return BoardFit(roles, country, remote_only), rest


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


def suits_remote_candidate(job: RawJob, fit: BoardFit = NO_CHOICES) -> bool:
    """A role that passes the candidate's own role, location and remote choices."""
    title = job.title.lower()
    if fit.roles and not any(word.lower() in title for word in fit.roles):
        return False
    places = [part.strip() for part in re.split(r"[·,;|/]", job.location_raw or "") if part.strip()]
    kind = _REMOTE_KINDS[job.remote]
    return open_to_remote_candidate(
        {
            "remote_type": kind,
            "location": places,
            "description": job.description_html or "",
        },
        country=fit.country,
        remote_only=fit.remote_only,
    )


@dataclass(frozen=True, slots=True)
class BoardScore:
    ats: str
    slug: str
    open_roles: int
    suitable: int


def score_board(
    ats: str, slug: str, jobs: Sequence[RawJob], fit: BoardFit = NO_CHOICES
) -> BoardScore:
    return BoardScore(
        ats, slug, len(jobs), sum(1 for job in jobs if suits_remote_candidate(job, fit))
    )


def best_boards(scores: Iterable[BoardScore], *, keep: int) -> list[BoardScore]:
    """The boards with the most suitable roles; boards with none are left out."""
    useful = [score for score in scores if score.suitable > 0]
    useful.sort(key=lambda s: (-s.suitable, -s.open_roles, s.ats, s.slug))
    return useful[: max(0, keep)]
