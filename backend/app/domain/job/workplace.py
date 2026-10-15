"""The workplace-arrangement vocabulary: remote, hybrid, on-site.

It lives on its own rather than in `job` because two layers need it:
`Job.remote_type` names what a posting offers, and
`SearchPreferences.workplace_types` names what a candidate accepts. The
import direction between those two is the other way round — preferences
must not import the job aggregate — so the shared words live below both.

`UNKNOWN` never satisfies a workplace filter, for the same reason it
never satisfies a scope: a posting that does not say where the work
happens has not answered the question the candidate asked.
"""

from __future__ import annotations

from enum import StrEnum


class RemoteType(StrEnum):
    """Where the work happens. `UNKNOWN` never satisfies a remote filter."""

    REMOTE = "REMOTE"
    HYBRID = "HYBRID"
    ONSITE = "ONSITE"
    UNKNOWN = "UNKNOWN"


__all__ = ["RemoteType"]
