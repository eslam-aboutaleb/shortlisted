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
    """What one source is allowed to do."""

    name: str
    allowed: bool
    requires_config: bool = False
    modes: tuple[SourceMode, ...] = ()
    notes: str = ""


class LinkedInPolicy:
    """LinkedIn is never scraped and never automated (spec §11).

    The only permitted integrations are user-pasted job URLs,
    imported job alerts and manual browser handoff. There is
    deliberately no search path: a source that cannot search
    cannot scrape at scale.
    """

    NAME = "linkedin"
    MODES = (SourceMode.PASTED_URL, SourceMode.JOB_ALERT, SourceMode.MANUAL)
    FORBIDDEN = ("scraping", "browser_automation", "search")

    @classmethod
    def allows(cls, mode: SourceMode) -> bool:
        return mode in cls.MODES


class CompliancePolicy:
    """The registration gate, driven by the settings allow-list."""

    def __init__(self, settings: ComplianceSettings) -> None:
        self._allowed = frozenset(settings.allowed_sources)

    def compliance_for(self, name: str) -> SourceCompliance:
        """The compliance metadata for one source."""
        if name == LinkedInPolicy.NAME:
            return SourceCompliance(
                name=name,
                allowed=name in self._allowed,
                modes=LinkedInPolicy.MODES,
                notes=(
                    "user-pasted URLs, job alerts and manual handoff "
                    "only; no scraping, no browser automation"
                ),
            )
        return SourceCompliance(
            name=name,
            allowed=name in self._allowed,
            modes=tuple(SourceMode),
        )

    def can_register(self, name: str, *, mode: SourceMode = SourceMode.SEARCH) -> bool:
        """Whether `name` may be registered for `mode`."""
        if name not in self._allowed:
            return False
        return name != LinkedInPolicy.NAME or LinkedInPolicy.allows(mode)

    def require_registrable(self, name: str, *, mode: SourceMode = SourceMode.SEARCH) -> None:
        """Raise `BlockedError` unless `name` may register for `mode`."""
        if not self.can_register(name, mode=mode):
            raise BlockedError(
                f"source {name!r} may not be registered in {mode.value} mode",
                rule="source_allow_list",
                details={"source": name, "mode": mode.value},
            )


__all__ = [
    "CompliancePolicy",
    "LinkedInPolicy",
    "SourceCompliance",
    "SourceMode",
]
