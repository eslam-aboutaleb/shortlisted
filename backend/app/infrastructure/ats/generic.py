"""The generic ATS adapter: the heuristic fallback (spec §24).

Used only when no specific adapter claims the URL. It carries
no vendor knowledge beyond what every HTML form shares, so its
extraction is the baseline every platform adapter must match:
the same `ApplicationForm` contract, the same field metadata,
the same escalation of anything it cannot resolve.
"""

from __future__ import annotations

from app.infrastructure.ats.base import BaseATSAdapter


class GenericATSAdapter(BaseATSAdapter):
    """Heuristic extraction for any form.

    The adapter claims no host (`host_patterns` is empty):
    the registry falls back to it only after every specific
    adapter has declined the URL. All extraction, filling and
    detection is inherited from `BaseATSAdapter`.
    """

    name = "generic"
    host_patterns: tuple[str, ...] = ()
    capabilities = frozenset({"fill", "navigate"})


__all__ = ["GenericATSAdapter"]
