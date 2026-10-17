"""Identifier aliases and shared scalar types.

`candidate_id` appears on every table from day one even though v1 is
single-user. Retro-fitting tenancy onto a live schema is how data leaks between
candidates, so the column is a first-class part of every key and index.
"""

from __future__ import annotations

import re
from typing import NewType

# Opaque string identifiers. NewType, not UUID: ids arrive from several
# generators (uuid4, sequential test ids, imported external ids) and forcing a
# UUID type would lie about that.
CandidateId = NewType("CandidateId", str)
JobId = NewType("JobId", str)
ApplicationId = NewType("ApplicationId", str)
ResumeId = NewType("ResumeId", str)
RunId = NewType("RunId", str)
WorkflowId = NewType("WorkflowId", str)
TraceId = NewType("TraceId", str)
FactId = NewType("FactId", str)
AnswerId = NewType("AnswerId", str)
SessionId = NewType("SessionId", str)
BatchRunId = NewType("BatchRunId", str)

#: The single candidate for the local-first v1 install. Every row carries it.
DEFAULT_CANDIDATE_ID = CandidateId("local-candidate")

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(value: str, *, max_length: int = 64) -> str:
    """Lower-case, dash-separated slug. Stable, so it is safe in filenames."""
    slug = _SLUG_RE.sub("-", value.strip().lower()).strip("-")
    return slug[:max_length].strip("-")


__all__ = [
    "DEFAULT_CANDIDATE_ID",
    "AnswerId",
    "ApplicationId",
    "BatchRunId",
    "CandidateId",
    "FactId",
    "JobId",
    "ResumeId",
    "RunId",
    "SessionId",
    "TraceId",
    "WorkflowId",
    "slugify",
]
