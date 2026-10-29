"""The Celery application.

`make dev-worker` and `make dev-beat` import `celery_app` from
here. Construction is a pure function of `Settings`: the broker
URL, the queue set, the default queue and the routing table all
come from configuration, never from hard-coded values. Task
implementations live in `app.workers` and are discovered, not
imported.
"""

from __future__ import annotations

import importlib
from typing import Any

from celery import Celery
from celery.schedules import crontab
from kombu import Queue

from app.config.settings import QueueConcurrency, Settings, get_settings

#: The modules that declare Celery tasks. A worker only knows about a task
#: once its module has been imported, so this list is what makes `[tasks]`
#: non-empty in a real worker.
_TASK_MODULES: tuple[str, ...] = (
    "app.workers.discovery",
    "app.workers.enrichment",
    "app.workers.scoring",
    "app.workers.applications",
    "app.workers.batch",
    "app.workers.retention",
    "app.workers.profiles",
    "app.workers.mcp_operations",
)


def _queue_names() -> tuple[str, ...]:
    return tuple(QueueConcurrency.model_fields)


def _beat_schedule(settings: Settings) -> dict[str, dict[str, Any]]:
    """The periodic schedule, built from settings and never hard-coded.

    Celery Beat needs a schedule object, not the cron string itself. Parse the
    deployment's five fields into a `crontab`; a malformed expression then
    fails at startup instead of leaving Beat with a string that cannot run.

    The tick is routed onto the `discovery` queue itself rather than onto
    `celery`. The tick publishes deliveries and finishes; running that publisher
    in front of the consumers it feeds is how a queue starves.
    """
    from app.workers.names import (
        APPLICATIONS_QUEUE,
        DISCOVERY_BEAT_TASK,
        DISCOVERY_QUEUE,
        RETENTION_TASK,
    )

    options = {"expires": settings.queue.visibility_timeout_seconds}
    minute, hour, day_of_month, month_of_year, day_of_week = settings.queue.discovery_cron.split()
    cadence = crontab(
        minute=minute,
        hour=hour,
        day_of_month=day_of_month,
        month_of_year=month_of_year,
        day_of_week=day_of_week,
    )
    schedule = {
        "scheduled-discovery": {
            "task": DISCOVERY_BEAT_TASK,
            "schedule": cadence,
            "options": {"queue": DISCOVERY_QUEUE, **options},
        },
        # Retention rides the same cron on purpose: both are the daily
        # housekeeping the operator set `discovery_cron` for, and a second cron
        # setting is a second thing to configure wrongly.
        "retention-purge": {
            "task": RETENTION_TASK,
            "schedule": cadence,
            "options": {"queue": APPLICATIONS_QUEUE, **options},
        },
    }

    if settings.mcp_server.worker_enabled:
        from app.workers.names import MCP_OPERATIONS_TASK

        schedule["mcp-operations"] = {
            "task": MCP_OPERATIONS_TASK,
            "schedule": float(settings.mcp_server.worker_poll_seconds),
            "options": {"queue": DISCOVERY_QUEUE, **options},
        }
    return schedule


def create_celery_app(settings: Settings) -> Celery:
    """Build the Celery app from settings."""
    queue_settings = settings.queue
    names = _queue_names()
    app = Celery(
        "job-agent",
        broker=queue_settings.redis_url,
    )
    app.conf.update(
        task_queues=[Queue(name, routing_key=name) for name in names],
        task_default_queue=queue_settings.default_queue,
        task_routes={f"app.workers.{name}.*": {"queue": name} for name in names},
        worker_prefetch_multiplier=queue_settings.prefetch_multiplier,
        broker_transport_options={
            "visibility_timeout": queue_settings.visibility_timeout_seconds,
        },
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_retry_backoff=True,
        task_retry_backoff_max=600,
        broker_connection_retry_on_startup=True,
        beat_schedule=_beat_schedule(settings),
    )
    # A worker only knows about a task once its module has been imported.
    # `autodiscover_tasks(["app.workers"])` imports `<package>.tasks`, which
    # does not exist here — the tasks live in the modules named above — so
    # autodiscovery alone left a real worker with an EMPTY `[tasks]` list: it
    # started, connected to Redis, consumed all four queues and silently did
    # nothing. `_import_task_modules` is called at the bottom of this module,
    # once `celery_app` exists, because the task modules import it back.
    return app


def _import_task_modules() -> None:
    """Import every module that declares a task, after `celery_app` exists.

    The task modules do `from app.infrastructure.queue.celery_app import
    celery_app`, so importing them while this module is still executing
    would be a circular import. Binding the app first and importing after is
    what makes the registration work at all.
    """
    for module in _TASK_MODULES:
        importlib.import_module(module)


celery_app = create_celery_app(get_settings())
_import_task_modules()

__all__ = ["celery_app", "create_celery_app"]
