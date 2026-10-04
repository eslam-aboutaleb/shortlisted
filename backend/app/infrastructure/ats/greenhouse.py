"""The Greenhouse ATS adapter (spec §24, §94).

Greenhouse apply pages live on `*.greenhouse.io`. The
adapter's vendor knowledge is centralised here: the
predictable `application_`-prefixed control ids, in one
class-level selector map. Extraction, filling and
detection are inherited from `BaseATSAdapter`, so the
`ApplicationForm` contract is the generic one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from app.infrastructure.ats.base import BaseATSAdapter


class GreenhouseAdapter(BaseATSAdapter):
    """The adapter for Greenhouse-hosted application forms."""

    name = "greenhouse"
    host_patterns = ("greenhouse.io",)
    capabilities = frozenset({"fill", "navigate"})

    #: Greenhouse prefixes its control ids with the form
    #: name. The map is the last resort: labels are tried
    #: first, per the selector strategy (spec §94).
    FIELD_SELECTORS: ClassVar[Mapping[str, str]] = {
        "first_name": "#application_first_name",
        "last_name": "#application_last_name",
        "email": "#application_email",
        "phone": "#application_phone",
    }


__all__ = ["GreenhouseAdapter"]
