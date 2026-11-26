"""The Workable ATS adapter (spec §24, §94).

Workable apply pages live on `apply.workable.com`. The form is a
React app, so labels carry decorative markup, but every control keeps a
stable `name` and `id` (`firstname`, `lastname`, `email`, `phone`,
`summary`, and `QA_<number>` for each custom question), so the adapter
promotes the name strategy right after the label ones. Workable also
stamps `data-ui` on controls; the base selector strategy has no
strategy for it, so it is not used.

Two properties of the real form, read from the live Gramian apply page,
shape what this adapter can honestly claim:

* choice questions are radio inputs hidden behind styled labels, so a
  fill has to go through the label text, not the input;
* the resume is a file input Workable hides behind a "Choose file" control.

Extraction, filling and detection are inherited from
`BaseATSAdapter`, so the `ApplicationForm` contract is the generic one.
Declaring `fill` and `navigate` states what the code attempts. It is not
a verified-live claim: see the PR for what was and was not run.
"""

from __future__ import annotations

from app.domain.ats.form import ResolutionStrategy
from app.infrastructure.ats.base import BaseATSAdapter


class WorkableAdapter(BaseATSAdapter):
    """The adapter for Workable-hosted application forms."""

    name = "workable"
    host_patterns = ("workable.com",)
    capabilities = frozenset({"fill", "navigate"})

    #: Workable keeps `name` and `id` stable on every control, so `name`
    #: is probed before placeholder, and `data-testid` last because the
    #: form does not carry one.
    SELECTOR_CHAIN = (
        ResolutionStrategy.LABEL,
        ResolutionStrategy.ARIA_ROLE,
        ResolutionStrategy.LABEL_PARTIAL,
        ResolutionStrategy.NAME,
        ResolutionStrategy.ID,
        ResolutionStrategy.PLACEHOLDER,
        ResolutionStrategy.TEST_ID,
    )


__all__ = ["WorkableAdapter"]
