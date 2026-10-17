"""Unit tests: importing a worker connects to nothing.

The rule is explicit — a worker module must be importable with no
broker and no Redis — and CI runs unit tests without either. A module-level
`Redis(...)` would connect eagerly and take the whole suite down, so this is
pinned as a test rather than left to whoever notices.

Sockets are blocked at the lowest level rather than monkeypatched per library: a
patch can be missed, but `socket.socket.__init__` raising covers every connection
path any of these modules could take.
"""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

WORKER_MODULES = [
    "app.workers",
    "app.workers.checkpoints",
    "app.workers.discovery",
    "app.workers.enrichment",
    "app.workers.limits",
    "app.workers.names",
    "app.workers.retention",
    "app.workers.runtime",
    "app.workers.scoring",
    "app.workers.applications",
]

pytestmark = pytest.mark.unit


@pytest.fixture
def no_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail loudly on any attempt to open a connection.

    The class itself is left alone: `ssl` subclasses `socket.socket` while
    importing, so swapping the class out for a function breaks the import
    rather than the connection it was meant to catch.
    """

    def _refuse(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise AssertionError("a worker module connected at import time")

    monkeypatch.setattr(socket.socket, "connect", _refuse, raising=False)
    monkeypatch.setattr(socket.socket, "connect_ex", _refuse, raising=False)
    monkeypatch.setattr(socket, "create_connection", _refuse)


#: Importing with connections blocked needs a fresh interpreter, not a doctored
#: one. Popping the worker modules and re-importing them in-process replaces the
#: task objects every other test file holds a reference to, so a test that
#: merely checked `sys.modules` ended up breaking `celery_app.tasks` for the
#: rest of the suite — an order-dependent failure that had nothing to do with
#: import safety. A subprocess also proves the stronger claim: the modules
#: import in a process that has never had a broker or a Redis client.
#:
#: `socket.socket.connect` is blocked rather than `socket.socket` itself,
#: because the risk is a connection, not the existence of the class: `ssl`
#: declares `class SSLSocket(socket)` at import time, so replacing the class
#: with a function breaks any interpreter that imports `ssl` for the first time.
_IMPORT_PROBE = """
import socket, sys


def _refuse(*args, **kwargs):
    raise AssertionError("a worker module connected at import time")


socket.socket.connect = _refuse
socket.socket.connect_ex = _refuse
socket.create_connection = _refuse

for name in {modules!r}:
    __import__(name)

print("OK")
"""


def _assert_imports_cleanly(modules: list[str]) -> None:
    script = _IMPORT_PROBE.format(modules=tuple(modules))
    import os

    from tests.conftest import LLM_MODELS

    env = dict(os.environ)
    for role, model in LLM_MODELS.items():
        env.setdefault(f"APP_LLM__MODELS__{role.upper()}", model)
    env.setdefault("APP_ENVIRONMENT", "test")
    env.setdefault("APP_SECURITY__MASTER_KEY", "test-only-master-key-not-a-secret")

    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[3],
        env=env,
        check=False,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert "OK" in result.stdout


def test_every_worker_module_imports_in_a_process_with_every_socket_blocked() -> None:
    _assert_imports_cleanly(list(WORKER_MODULES))


def test_the_celery_app_itself_imports_with_every_socket_blocked() -> None:
    _assert_imports_cleanly(["app.infrastructure.queue.celery_app"])


def test_no_redis_client_exists_until_the_store_is_opened(
    no_sockets: None,
) -> None:
    """`RedisCounterStore(url)` binds nothing; `open()` is what connects."""
    from app.workers.limits import RedisCounterStore

    counter = RedisCounterStore("redis://127.0.0.1:6399/3")
    assert counter._client is None


def test_using_an_unopened_counter_store_fails_loudly_rather_than_connecting() -> None:
    """Without the block: an event loop opens a Unix socket of its own.

    The failure this guards against is a lazy client becoming an implicit eager
    one, so the assertion is that the call refuses instead of dialling out.
    """
    import asyncio

    from app.domain.common.errors import PermanentError
    from app.workers.limits import RedisCounterStore

    counter = RedisCounterStore("redis://127.0.0.1:6399/3")

    with pytest.raises(PermanentError):
        asyncio.run(counter.in_flight())


def test_the_runtime_is_not_built_at_import(
    no_sockets: None,
) -> None:
    """`get_runtime()` builds the adapters; importing the module does not."""
    from app.workers import runtime

    assert runtime._runtime is None


def test_the_runtime_is_built_once_and_reused(
    no_sockets: None,
) -> None:
    from app.config.settings import load_settings
    from app.workers import runtime

    runtime.reset_runtime()
    settings = load_settings(
        _env_file=None,
        llm={
            "models": {
                "extraction": "test/extraction",
                "classification": "test/classification",
                "embeddings": "test/embeddings",
                "job_matching": "test/matching",
                "answer_generation": "test/answers",
                "validation": "test/validation",
            }
        },
    )
    try:
        first = runtime.build_runtime(settings)
        second = runtime.build_runtime(settings)
        assert first is not second
        runtime.set_runtime(first)
        assert runtime.get_runtime() is first
    finally:
        runtime.reset_runtime()


def test_every_task_name_routes_to_the_queue_it_is_named_for() -> None:
    from app.config.settings import QueueConcurrency
    from app.workers.names import (
        APPLICATIONS_QUEUE,
        APPLICATIONS_TASK,
        DISCOVERY_BEAT_TASK,
        DISCOVERY_QUEUE,
        DISCOVERY_TASK,
        ENRICHMENT_QUEUE,
        ENRICHMENT_TASK,
        RETENTION_TASK,
        SCORING_QUEUE,
        SCORING_TASK,
    )

    pairs = [
        (DISCOVERY_TASK, DISCOVERY_QUEUE),
        (ENRICHMENT_TASK, ENRICHMENT_QUEUE),
        (SCORING_TASK, SCORING_QUEUE),
        (APPLICATIONS_TASK, APPLICATIONS_QUEUE),
        (RETENTION_TASK, APPLICATIONS_QUEUE),
    ]
    for task_name, queue in pairs:
        assert queue in QueueConcurrency.model_fields, f"{queue} is not a worker queue"
        assert task_name.startswith(f"app.workers.{queue}."), (
            f"{task_name} would fall through to the default queue"
        )
    assert DISCOVERY_BEAT_TASK.startswith(f"app.workers.{DISCOVERY_QUEUE}.")
