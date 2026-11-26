"""Unit tests: the Celery app is built from settings, never hard-coded.

The broker URL, the queue set, the default queue and the routing
table must all flow from `QueueSettings`, so a deployment changes
configuration rather than code. Task implementations live in
`app.workers` and are discovered, not imported here.
"""

from __future__ import annotations

import importlib

from celery import Celery

from app.config.settings import QueueConcurrency, Settings, load_settings

LLM_MODELS: dict[str, str] = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
    "tailoring": "test/tailoring",
}


def _settings(**overrides: object) -> Settings:
    return load_settings(_env_file=None, llm={"models": LLM_MODELS}, **overrides)


def test_importing_the_module_yields_a_celery_app() -> None:
    from app.infrastructure.queue.celery_app import celery_app

    assert isinstance(celery_app, Celery)


def test_the_module_app_is_built_from_the_process_settings() -> None:
    from app.config.settings import get_settings
    from app.infrastructure.queue import celery_app as celery_module

    # `reload` rebinds `celery_module.celery_app` to a brand new Celery
    # instance, and that binding is process-global for the rest of the run. Any
    # worker module already imported bound its `@celery_app.task` to the
    # *previous* instance, so a later test that compares those tasks against
    # this module's app fails intermittently depending on which test imported a
    # worker first. Restore the original object so this test cannot decide
    # whether an unrelated one passes.
    original = celery_module.celery_app
    try:
        celery_module = importlib.reload(celery_module)
        assert (
            celery_module.celery_app.conf.broker_url == get_settings().queue.redis_url
        )
    finally:
        celery_module.celery_app = original


def test_task_queues_match_queue_settings() -> None:
    from app.infrastructure.queue.celery_app import celery_app

    expected = set(QueueConcurrency.model_fields)
    declared = {queue.name for queue in celery_app.conf.task_queues}
    assert declared == expected


def test_the_broker_url_comes_from_settings() -> None:
    from app.infrastructure.queue.celery_app import create_celery_app

    redis_url = "redis://127.0.0.1:9999/5"
    app = create_celery_app(_settings(queue={"redis_url": redis_url}))
    assert app.conf.broker_url == redis_url


def test_the_default_queue_and_routes_come_from_settings() -> None:
    from app.infrastructure.queue.celery_app import create_celery_app

    app = create_celery_app(_settings(queue={"default_queue": "scoring"}))
    assert app.conf.task_default_queue == "scoring"
    assert app.conf.task_routes["app.workers.scoring.*"] == {"queue": "scoring"}


def test_every_task_module_is_imported_so_the_worker_can_run_anything() -> None:
    """The invariant that matters is registered tasks, not discovery bookkeeping.

    This test used to assert that `app.workers.tasks` appeared in
    `loader.task_modules`, which is only Celery's own record of what it was
    asked to look for. It passed while a real worker printed an EMPTY
    `[tasks]` list and could not execute anything, because the tasks live in
    `app.workers.{discovery,enrichment,scoring,applications,retention}` and
    there is no `app.workers.tasks` module to find.
    """
    from app.infrastructure.queue.celery_app import celery_app
    from app.workers.names import ALL_TASK_NAMES

    registered = set(celery_app.tasks)
    missing = sorted(set(ALL_TASK_NAMES) - registered)
    assert not missing, f"tasks declared but never registered: {missing}"


def test_retry_and_backoff_defaults_are_set() -> None:
    from app.infrastructure.queue.celery_app import create_celery_app

    app = create_celery_app(_settings())
    assert app.conf.task_acks_late is True
    assert app.conf.task_reject_on_worker_lost is True
    assert app.conf.task_retry_backoff is True
    assert app.conf.broker_transport_options["visibility_timeout"] == (
        _settings().queue.visibility_timeout_seconds
    )
