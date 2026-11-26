"""Source compliance: the registration allow-list (spec §11).

Compliance is default-deny. A source name that is not in
the settings allow-list cannot be registered at all, and
a listed source may still be restricted in *how* it may
be used: LinkedIn is never scraped and never automated —
only user-pasted URLs, imported job alerts and manual
browser handoff are permitted.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from app.config.settings import ComplianceSettings
from app.domain.common.errors import BlockedError


class SourceMode(StrEnum):
    """How a source may be used (spec §11)."""

    SEARCH = "search"
    PASTED_URL = "pasted_url"
    JOB_ALERT = "job_alert"
    MANUAL = "manual"


@dataclass(frozen=True, slots=True)
class SourceCompliance:
    """What one source is allowed to do.

    `name` is the source's *kind* — the word the allow-list
    matches — and `identity` says which board of that kind the
    registration is about, when it is about one. The identity is
    carried for the record and is never what was matched.
    """

    name: str
    allowed: bool
    requires_config: bool = False
    modes: tuple[SourceMode, ...] = ()
    notes: str = ""
    identity: str = ""


class LinkedInPolicy:
    """LinkedIn is never scraped and never automated without an opt-in (spec §11).

    The default permitted integrations are user-pasted job URLs,
    imported job alerts and manual browser handoff. There is
    deliberately no default search path: a source that cannot
    search cannot scrape at scale.

    `SEARCH` opens only when the operator supplies their own
    LinkedIn credentials in the source config — supplying them is
    the informed, recorded decision that accepts what an automated
    signed-in session carries: it violates LinkedIn's User
    Agreement, the private API it reads can change without notice,
    and the account behind it can be restricted or banned. The
    opt-in widens search alone: applications through LinkedIn stay
    manual whatever is set.
    """

    NAME = "linkedin"
    MODES = (SourceMode.PASTED_URL, SourceMode.JOB_ALERT, SourceMode.MANUAL)
    FORBIDDEN = ("scraping", "browser_automation", "search")

    @classmethod
    def allows(cls, mode: SourceMode, *, automation_opt_in: bool = False) -> bool:
        if mode in cls.MODES:
            return True
        return mode is SourceMode.SEARCH and automation_opt_in


class CompliancePolicy:
    """The registration gate, driven by the settings allow-list."""

    def __init__(self, settings: ComplianceSettings, *, linkedin_search: bool = False) -> None:
        self._allowed = frozenset(settings.allowed_sources)
        self._linkedin_opt_in = linkedin_search

    def compliance_for(self, name: str, *, identity: str = "") -> SourceCompliance:
        """The compliance metadata for one source registration.

        `name` is the kind the allow-list answers for and `identity`
        is which board of that kind asked: one `greenhouse` entry
        covers a deployment's whole board list, and a kind nobody
        listed stays refused for every board it ever names.
        """
        if name == LinkedInPolicy.NAME:
            modes = LinkedInPolicy.MODES + ((SourceMode.SEARCH,) if self._linkedin_opt_in else ())
            return SourceCompliance(
                name=name,
                allowed=name in self._allowed,
                modes=modes,
                notes=(
                    "search enabled by the operator's explicit automation "
                    "opt-in; account risk accepted"
                    if self._linkedin_opt_in
                    else "user-pasted URLs, job alerts and manual handoff "
                    "only; no scraping, no browser automation"
                ),
                identity=identity,
            )
        return SourceCompliance(
            name=name,
            allowed=name in self._allowed,
            modes=tuple(SourceMode),
            identity=identity,
        )

    def can_register(self, name: str, *, mode: SourceMode = SourceMode.SEARCH) -> bool:
        """Whether `name` may be registered for `mode`.

        The question is asked about a kind and answered about a
        kind: several boards register through one allow-list entry,
        and an unlisted kind is refused whichever board asks.
        """
        if name not in self._allowed:
            return False
        return name != LinkedInPolicy.NAME or LinkedInPolicy.allows(
            mode, automation_opt_in=self._linkedin_opt_in
        )

    def require_registrable(
        self,
        name: str,
        *,
        mode: SourceMode = SourceMode.SEARCH,
        identity: str = "",
    ) -> None:
        """Raise `BlockedError` unless `name` may register for `mode`.

        `identity` names the board the refused registration was
        about, so a deployment that lists five boards and is told
        "one source was left unregistered" can still see which. It
        is audit detail, not part of the verdict.
        """
        if not self.can_register(name, mode=mode):
            details: dict[str, Any] = {"source": name, "mode": mode.value}
            if identity:
                details["identity"] = identity
            raise BlockedError(
                f"source {name!r} may not be registered in {mode.value} mode",
                rule="source_allow_list",
                details=details,
            )


__all__ = [
    "CompliancePolicy",
    "LinkedInPolicy",
    "SourceCompliance",
    "SourceMode",
]
