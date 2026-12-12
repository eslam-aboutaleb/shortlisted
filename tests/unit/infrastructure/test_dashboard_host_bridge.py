"""Dashboard intents must be bounded, secret-free and never duplicate searches."""

import pytest

from app.infrastructure.host_bridge import compact_event, host_prompt
from app.interfaces.api.middleware.host_bridge import action_kind, safe_values

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "path",
    [
        "/api/settings",
        "/api/settings/options",
        "/api/settings/system",
        "/api/standing-facts/location",
        "/api/profile",
        "/api/automation",
        "/api/connections/search/configure",
        "/api/resumes/upload",
        "/api/mcp/grants/grant-1",
        "/api/sources/linkedin/session",
        "/api/jobs/job-1/not-interested",
    ],
)
def test_saved_configuration_surfaces_notify(path):
    assert action_kind("PATCH", path) == "configuration_changed"
    assert action_kind("GET", path) is None


def test_search_is_an_observation_not_a_second_search_command():
    assert action_kind("POST", "/api/search") == "search_requested"
    assert action_kind("POST", "/api/mcp/v1/tools/get_dashboard_updates") is None
    prompt = host_prompt([{"id": "event-1", "kind": "search_requested", "path": "/api/search"}])
    assert "Do not start a duplicate search" in prompt
    assert "do not" in prompt.lower()


def test_nested_secrets_and_unbounded_values_do_not_reach_host():
    safe = safe_values(
        {
            "api_key": "private",
            "nested": {"access_token": "private"},
            "role": "x" * 1000,
            "countries": ["EG", "US"],
        }
    )
    assert "private" not in str(safe)
    assert len(safe["role"]) == 300
    assert safe["countries"] == ["EG", "US"]


def test_host_context_omits_repeated_settings_and_keeps_search_overrides():
    settings = compact_event(
        {
            "id": "a",
            "kind": "configuration_changed",
            "path": "/api/settings",
            "payload": {"values": {"included_roles": ["Engineer"]}},
        }
    )
    assert "values" not in settings["payload"]
    search = compact_event(
        {
            "id": "b",
            "kind": "search_requested",
            "path": "/api/search",
            "payload": {"values": {"overrides": {"locations": ["United States"]}}},
        }
    )
    assert search["payload"]["values"]["overrides"]["locations"] == ["United States"]
