"""Unit tests: the Celery app is built from settings, never hard-coded.

The broker URL, the queue set, the default queue and the routing
table must all flow from `QueueSettings`, so a deployment changes
configuration rather than code. Task implementations live in
`app.workers` and are discovered, not imported here.
"""

from __future__ import annotations

import importlib
import sys
import types

import pytest
from celery import Celery, signals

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

    celery_module = importlib.reload(celery_module)
    assert (
        celery_module.celery_app.conf.broker_url
        == get_settings().queue.redis_url
    )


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


def test_tasks_are_discovered_from_the_workers_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.infrastructure.queue.celery_app import celery_app

    fake = types.ModuleType("app.workers.tasks")
    monkeypatch.setitem(sys.modules, "app.workers.tasks", fake)
    signals.import_modules.send(sender=celery_app)
    assert "app.workers.tasks" in celery_app.loader.task_modules


def test_retry_and_backoff_defaults_are_set() -> None:
    from app.infrastructure.queue.celery_app import create_celery_app

    app = create_celery_app(_settings())
    assert app.conf.task_acks_late is True
    assert app.conf.task_reject_on_worker_lost is True
    assert app.conf.task_retry_backoff is True
    assert app.conf.broker_transport_options["visibility_timeout"] == (
        _settings().queue.visibility_timeout_seconds
    )
