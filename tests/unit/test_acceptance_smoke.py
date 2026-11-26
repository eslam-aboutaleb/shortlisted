"""Startup races retry read-only probes without replaying smoke-test actions."""

from http.client import RemoteDisconnected
from unittest.mock import MagicMock

import pytest
from scripts import acceptance_smoke

pytestmark = pytest.mark.unit


def test_startup_connection_close_is_retried_with_a_short_timeout(monkeypatch):
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b"ready"
    probe = MagicMock(side_effect=[RemoteDisconnected("starting"), response])
    monkeypatch.setattr(acceptance_smoke, "open_fixture_url", probe)
    monkeypatch.setattr(acceptance_smoke.time, "sleep", MagicMock())
    assert (
        acceptance_smoke.wait_for_fixture_url("http://127.0.0.1:18010/api/health")
        == b"ready"
    )
    assert probe.call_count == 2
    for call in probe.call_args_list:
        assert call.args == ("http://127.0.0.1:18010/api/health",)
        assert call.kwargs == {"timeout": 5}


def test_readiness_deadline_surfaces_the_last_startup_error(monkeypatch):
    probe = MagicMock(side_effect=RemoteDisconnected("still starting"))
    monkeypatch.setattr(acceptance_smoke, "open_fixture_url", probe)
    monkeypatch.setattr(
        acceptance_smoke.time, "monotonic", MagicMock(side_effect=[0, 1, 181])
    )
    with pytest.raises(RemoteDisconnected, match="still starting"):
        acceptance_smoke.wait_for_fixture_url("http://127.0.0.1:18010/api/health")
    assert probe.call_count == 1


def test_mutating_requests_do_not_retry_connection_failures(monkeypatch):
    probe = MagicMock(side_effect=RemoteDisconnected("outcome unknown"))
    monkeypatch.setattr(acceptance_smoke, "open_fixture_url", probe)
    with pytest.raises(RemoteDisconnected, match="outcome unknown"):
        acceptance_smoke.request("/assistant/threads", {"title": "one request"})
    assert probe.call_count == 1
