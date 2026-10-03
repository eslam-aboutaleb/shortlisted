"""The Celery application.

`make dev-worker` and `make dev-beat` import `celery_app` from
here. Construction is a pure function of `Settings`: the broker
URL, the queue set, the default queue and the routing table all
come from configuration, never from hard-coded values. Task
implementations live in `app.workers` and are discovered, not
imported.
"""

from __future__ import annotations

from celery import Celery
from kombu import Queue

from app.config.settings import QueueConcurrency, Settings, get_settings


def _queue_names() -> tuple[str, ...]:
    return tuple(QueueConcurrency.model_fields)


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
    )
    app.autodiscover_tasks(["app.workers"])
    return app


celery_app = create_celery_app(get_settings())

__all__ = ["celery_app", "create_celery_app"]
