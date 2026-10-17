"""Opt-in worker composition for synthetic acceptance only; production tasks are reused."""

from celery.signals import worker_init

from app.infrastructure.queue.celery_app import celery_app
from app.workers.runtime import build_runtime, set_runtime
from tests.fixtures.acceptance_app import FixtureModel, FixtureSource, fixture_settings


@worker_init.connect
def configure_fixture_runtime(**_kwargs):
    set_runtime(
        build_runtime(
            fixture_settings(),
            sources=(FixtureSource(),),
            llm=FixtureModel(),
        )
    )


__all__ = ["celery_app"]
