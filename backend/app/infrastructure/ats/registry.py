"""The ATS adapter registry (spec §24, §58).

Resolution is first-match in registration order, with
the generic adapter as the fallback when nothing claims
the URL. A host pattern may be claimed by exactly one
adapter: two adapters for the same pattern is a
composition error, because which one would win would
be an accident of registration order.

This registry implements the ATS-facing half of the
`Registry` port (`register_ats`, `ats_for`); the
composition root wires it alongside the source
registry at startup.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.domain.common.errors import PermanentError
from app.domain.ports import ATSAdapter
from app.infrastructure.ats.generic import GenericATSAdapter


class ATSAdapterRegistry:
    """The plugin registry for ATS adapters."""

    def __init__(self, *, generic: ATSAdapter | None = None) -> None:
        self._generic = generic if generic is not None else GenericATSAdapter()
        self._adapters: dict[str, ATSAdapter] = {}
        self._claimants: dict[str, str] = {}

    def register_ats(self, adapter: ATSAdapter) -> None:
        """Register an adapter.

        A duplicate name, or a host pattern another
        adapter already claims, is an error: the
        registry is mutated only after every check
        passes, so a rejected registration stores
        nothing.
        """
        if adapter.name in self._adapters:
            raise PermanentError(
                f"an ATS adapter named {adapter.name!r} is already registered",
                details={"name": adapter.name},
            )
        for pattern in adapter.host_patterns:
            claimant = self._claimants.get(pattern)
            if claimant is not None:
                raise PermanentError(
                    f"host pattern {pattern!r} is already claimed by adapter {claimant!r}",
                    details={"pattern": pattern, "claimed_by": claimant},
                )
        self._adapters[adapter.name] = adapter
        for pattern in adapter.host_patterns:
            self._claimants[pattern] = adapter.name

    def ats_for(self, url: str) -> ATSAdapter | None:
        """The first registered adapter that claims the
        URL, or the generic fallback when none does."""
        for adapter in self._adapters.values():
            if adapter.can_handle(url):
                return adapter
        return self._generic

    def adapters(self) -> Sequence[ATSAdapter]:
        """The registered adapters, in registration order.

        The generic fallback is not listed: it is not a
        platform, and listing it would hide which
        adapters are actually wired.
        """
        return tuple(self._adapters.values())


__all__ = ["ATSAdapterRegistry"]
