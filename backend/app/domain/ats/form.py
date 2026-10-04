"""The ATS form model (spec §25) and the selector-strategy value objects.

The form DTOs themselves live in `app.domain.ports` - the port module
is where every layer already imports them from - and are re-exported
here so `app.domain.ats.form` is the form model's home for the ATS
domain. This module adds the value objects the extraction pipeline
produces around the DTOs:

* `ResolutionStrategy` - the ordered vocabulary of how a field can be
  resolved to a page control (spec §94);
* `FieldResolution` - the outcome of one resolution attempt, carrying
  every strategy that was tried so a review can reconstruct why a
  field resolved the way it did, or why it was escalated instead of
  guessed.

Framework-free by the layering contract: no Playwright, no BeautifulSoup.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.domain.ports import (
    UNKNOWN_THRESHOLD,
    ApplicationField,
    ApplicationForm,
    FieldKind,
    ValidationRule,
    ValidationRuleKind,
)

__all__ = [
    "UNKNOWN_THRESHOLD",
    "ApplicationField",
    "ApplicationForm",
    "FieldKind",
    "FieldResolution",
    "ResolutionStrategy",
    "ValidationRule",
    "ValidationRuleKind",
]


class ResolutionStrategy(StrEnum):
    """How a field is resolved to a page control (spec §94).

    The order is the fallback chain: label-first resolution always
    precedes any CSS or XPath, because a label is the one thing a
    form author writes for the user. `AUTOMATION_ID` covers vendors
    that stamp their own stable attribute (Workday's
    `data-automation-id`); `PLATFORM` is a vendor-specific CSS
    selector from the adapter's centralised selector map; `CSS` and
    `XPATH` are the guarded last resort.
    """

    LABEL = "label"
    ARIA_ROLE = "aria_role"
    LABEL_PARTIAL = "label_partial"
    PLACEHOLDER = "placeholder"
    NAME = "name"
    ID = "id"
    TEST_ID = "test_id"
    AUTOMATION_ID = "automation_id"
    PLATFORM = "platform"
    CSS = "css"
    XPATH = "xpath"


@dataclass(frozen=True, slots=True)
class FieldResolution:
    """The outcome of resolving one field to a page control.

    `attempts` records every strategy tried, in order. An unresolved
    field (`resolved=False`) is escalated to the user, never guessed:
    a wrong locator fills the wrong control with the wrong answer.
    """

    field_id: str
    resolved: bool
    strategy: ResolutionStrategy | None = None
    selector: str | None = None
    confidence: float = 0.0
    attempts: tuple[ResolutionStrategy, ...] = ()
