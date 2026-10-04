"""The Ashby ATS adapter (spec §24, §94).

Ashby apply pages live on `*.ashbyhq.com`. Ashby maintains
a `data-testid` on every control, so the adapter promotes
the test-id strategy ahead of placeholder, name and id:
the vendor knowledge is the chain order, centralised in
the class. Extraction, filling and detection are inherited
from `BaseATSAdapter`, so the `ApplicationForm` contract
is the generic one.
"""

from __future__ import annotations

from app.domain.ats.form import ResolutionStrategy
from app.infrastructure.ats.base import BaseATSAdapter


class AshbyAdapter(BaseATSAdapter):
    """The adapter for Ashby-hosted application forms."""

    name = "ashby"
    host_patterns = ("ashbyhq.com",)
    capabilities = frozenset({"fill", "navigate"})

    #: Ashby stamps data-testid on every control, so the
    #: test-id strategy is probed before the generic
    #: attributes it would otherwise fall back to.
    SELECTOR_CHAIN = (
        ResolutionStrategy.LABEL,
        ResolutionStrategy.ARIA_ROLE,
        ResolutionStrategy.LABEL_PARTIAL,
        ResolutionStrategy.TEST_ID,
        ResolutionStrategy.PLACEHOLDER,
        ResolutionStrategy.NAME,
        ResolutionStrategy.ID,
    )


__all__ = ["AshbyAdapter"]
