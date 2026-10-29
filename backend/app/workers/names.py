"""The names the queue's wiring depends on.

They live here, in a module that imports nothing, because two modules need them
at import time and one of them is imported by the other: `celery_app` builds the
beat schedule when the module loads, and the task modules import `celery_app` to
register themselves. A name in either of those would be a circular import waiting
for whichever one Python reaches first.

The queue names are the keys of `QueueConcurrency`; the task names are what
`celery_app.task_routes` matches `app.workers.<queue>.*` against. Changing a queue
means changing `QueueConcurrency` and this file together, which is the point —
a queue whose name exists in only one of them is a queue nothing consumes.
"""

from __future__ import annotations

from typing import Final

DISCOVERY_QUEUE: Final[str] = "discovery"
DISCOVERY_TASK: Final[str] = "app.workers.discovery.run_discovery"
MCP_OPERATIONS_TASK: Final[str] = "app.workers.discovery.poll_mcp_operations"
DISCOVERY_BEAT_TASK: Final[str] = "app.workers.discovery.scheduled_discovery"

ENRICHMENT_QUEUE: Final[str] = "enrichment"
ENRICHMENT_TASK: Final[str] = "app.workers.enrichment.enrich_job"

SCORING_QUEUE: Final[str] = "scoring"
SCORING_TASK: Final[str] = "app.workers.scoring.score_jobs"

APPLICATIONS_QUEUE: Final[str] = "applications"
APPLICATIONS_TASK: Final[str] = "app.workers.applications.execute_application"

PROFILES_QUEUE: Final[str] = "profiles"
PROFILES_TASK: Final[str] = "app.workers.profiles.extract_profile"

#: The retention sweep is named under the applications queue on purpose: the
#: routing table is built from the keys of `QueueConcurrency`, and a task on the
#: default `celery` queue would sit unconsumed by `make dev-worker`.
RETENTION_TASK: Final[str] = "app.workers.applications.purge_screenshots"

#: Every task name the worker is expected to have registered. A module-level
#: list rather than a convention, so a test can compare it against what is
#: actually registered — "the worker started" is not the same claim as
#: "the worker can run something".
ALL_TASK_NAMES: Final[tuple[str, ...]] = (
    DISCOVERY_TASK,
    MCP_OPERATIONS_TASK,
    DISCOVERY_BEAT_TASK,
    ENRICHMENT_TASK,
    SCORING_TASK,
    APPLICATIONS_TASK,
    RETENTION_TASK,
    PROFILES_TASK,
)


__all__ = [
    "ALL_TASK_NAMES",
    "APPLICATIONS_QUEUE",
    "APPLICATIONS_TASK",
    "DISCOVERY_BEAT_TASK",
    "DISCOVERY_QUEUE",
    "DISCOVERY_TASK",
    "ENRICHMENT_QUEUE",
    "ENRICHMENT_TASK",
    "PROFILES_QUEUE",
    "PROFILES_TASK",
    "RETENTION_TASK",
    "SCORING_QUEUE",
    "SCORING_TASK",
]
