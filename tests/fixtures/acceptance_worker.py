"""Opt-in worker composition for synthetic acceptance only; production tasks are reused."""

from celery.signals import worker_init

from app.infrastructure.queue.celery_app import celery_app
from app.workers.runtime import build_runtime, set_runtime
from tests.fixtures.acceptance_app import (
    FixtureModel,
    FixtureSource,
    extraction_fail_check,
    fixture_settings,
)


@worker_init.connect
def configure_fixture_runtime(**_kwargs):
    settings = fixture_settings()
    set_runtime(
        build_runtime(
            settings,
            sources=(FixtureSource(),),
            # The same shared extraction-failure flag the web process
            # flips: extraction runs here, not there.
            llm=FixtureModel(fail_extraction=extraction_fail_check(settings.redis.url)),
        )
    )


__all__ = ["celery_app"]
