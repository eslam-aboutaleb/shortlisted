"""The Workday ATS adapter (spec §24, §94).

Workday apply pages live on `*.workday.com` and
`*.myworkdayjobs.com`. Workday renders element ids at
request time, so they are never stable selectors: the
adapter disables the ID strategy entirely and prefers
Workday's own stable attribute, `data-automation-id`.
Extraction, filling and detection are inherited from
`BaseATSAdapter`, so the `ApplicationForm` contract is
the generic one.
"""

from __future__ import annotations

from app.domain.ats.form import ResolutionStrategy
from app.infrastructure.ats.base import BaseATSAdapter


class WorkdayAdapter(BaseATSAdapter):
    """The adapter for Workday-hosted application forms."""

    name = "workday"
    host_patterns = ("workday.com", "myworkdayjobs.com")
    capabilities = frozenset({"fill", "navigate"})

    #: Workday's stable identifier is data-automation-id,
    #: probed before the generic attributes. The ID
    #: strategy stays in the chain for documentation but
    #: is skipped at runtime: `ids_are_stable` is False.
    SELECTOR_CHAIN = (
        ResolutionStrategy.LABEL,
        ResolutionStrategy.ARIA_ROLE,
        ResolutionStrategy.LABEL_PARTIAL,
        ResolutionStrategy.AUTOMATION_ID,
        ResolutionStrategy.PLACEHOLDER,
        ResolutionStrategy.NAME,
        ResolutionStrategy.ID,
        ResolutionStrategy.TEST_ID,
    )

    #: Workday renders ids at request time; a selector
    #: built on one breaks on the next page load.
    ids_are_stable = False


__all__ = ["WorkdayAdapter"]
