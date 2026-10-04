"""The Lever ATS adapter (spec §24, §94).

Lever apply pages live on `*.lever.co`. The adapter's
vendor knowledge is centralised here: Lever's unprefixed
control ids, in one class-level selector map. Extraction,
filling and detection are inherited from `BaseATSAdapter`,
so the `ApplicationForm` contract is the generic one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from app.infrastructure.ats.base import BaseATSAdapter


class LeverAdapter(BaseATSAdapter):
    """The adapter for Lever-hosted application forms."""

    name = "lever"
    host_patterns = ("lever.co",)
    capabilities = frozenset({"fill", "navigate"})

    #: Lever's apply form uses unprefixed control ids. The
    #: map is the last resort: labels are tried first, per
    #: the selector strategy (spec §94).
    FIELD_SELECTORS: ClassVar[Mapping[str, str]] = {
        "name": "#name",
        "email": "#email",
        "phone": "#phone",
        "comments": "#comments",
    }


__all__ = ["LeverAdapter"]
