"""The source registry (spec §58): explicit plugin registration."""

from __future__ import annotations

import pytest

from app.domain.common.errors import PermanentError
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.sources.registry import SourceRegistry


class _FakeSource:
    """A minimal JobSource stand-in."""

    def __init__(self, name: str, *, configured: bool = True) -> None:
        self.name = name
        self._configured = configured

    @property
    def requires_credentials(self) -> bool:
        return False

    async def is_configured(self) -> bool:
        return self._configured

    async def search(self, query: JobQuery) -> list[RawJob]:
        return []

    async def get_job(self, job_url: str) -> RawJob:
        raise PermanentError("not implemented")

    async def supports_application(self) -> bool:
        return False

    async def close(self) -> None:
        return None


async def test_register_and_lookup_by_name() -> None:
    registry = SourceRegistry()
    source = _FakeSource("alpha")
    registry.register_job_source(source)
    assert registry.get_job_source("alpha") is source


async def test_a_duplicate_name_is_rejected() -> None:
    registry = SourceRegistry()
    registry.register_job_source(_FakeSource("alpha"))
    with pytest.raises(PermanentError):
        registry.register_job_source(_FakeSource("alpha"))


async def test_an_unknown_name_is_an_error() -> None:
    registry = SourceRegistry()
    with pytest.raises(PermanentError):
        registry.get_job_source("nope")


async def test_unregister_removes_the_source() -> None:
    registry = SourceRegistry()
    registry.register_job_source(_FakeSource("alpha"))
    registry.unregister_job_source("alpha")
    assert registry.job_sources() == ()
    with pytest.raises(PermanentError):
        registry.get_job_source("alpha")


async def test_listing_returns_every_registered_source() -> None:
    registry = SourceRegistry()
    alpha = _FakeSource("alpha")
    beta = _FakeSource("beta")
    registry.register_job_source(alpha)
    registry.register_job_source(beta)
    assert set(registry.job_sources()) == {alpha, beta}


async def test_listing_configured_sources_skips_the_unconfigured() -> None:
    registry = SourceRegistry()
    ready = _FakeSource("ready")
    idle = _FakeSource("idle", configured=False)
    registry.register_job_source(ready)
    registry.register_job_source(idle)
    assert await registry.configured_sources() == (ready,)
