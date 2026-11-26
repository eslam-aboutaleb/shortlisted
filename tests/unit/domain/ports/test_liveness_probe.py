"""The `LivenessProbe` port: protocol conformance of the implementations."""

from __future__ import annotations

import httpx
import pytest

from app.domain.ports import LivenessProbe
from app.infrastructure.sources.liveness import HttpLivenessProbe, SourceLivenessProbe

pytestmark = pytest.mark.unit


class _FakeSource:
    """The smallest `get_job` a `SourceLivenessProbe` needs."""

    name = "fake"

    async def get_job(self, job_url: str) -> object:
        return object()


def _http_probe() -> HttpLivenessProbe:
    return HttpLivenessProbe(
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200))
        )
    )


async def test_http_probe_satisfies_the_liveness_probe_protocol() -> None:
    assert isinstance(_http_probe(), LivenessProbe)


async def test_source_probe_satisfies_the_liveness_probe_protocol() -> None:
    assert isinstance(SourceLivenessProbe(_FakeSource()), LivenessProbe)


async def test_the_protocol_carries_a_name_and_both_verbs() -> None:
    probe = SourceLivenessProbe(_FakeSource())
    assert probe.name == "fake"
    assert await probe.is_live("https://boards.example.com/jobs/1") is True
    assert await probe.is_live_batch(["https://boards.example.com/jobs/1"]) == {
        "https://boards.example.com/jobs/1": True
    }
