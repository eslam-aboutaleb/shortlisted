"""Focus shrinks schemas without ever adding a grant."""

import json

import pytest

from app.application.capabilities.external import CATALOG
from app.interfaces.mcp.tool_groups import focused_tools

pytestmark = pytest.mark.unit


def test_search_and_cv_catalogs_are_smaller_and_do_not_escalate():
    descriptors = [tool.descriptor() for tool in CATALOG]
    all_bytes = len(json.dumps(descriptors))
    for group in ("search", "cv", "apply", "review"):
        focused = focused_tools(descriptors, group)
        assert len(json.dumps(focused)) < all_bytes * 0.6
        assert all(item in descriptors for item in focused)
    read_only = [item for item in descriptors if item["name"] in {"get_capabilities", "list_jobs"}]
    assert [item["name"] for item in focused_tools(read_only, "cv")] == ["get_capabilities"]
    assert focused_tools(descriptors, "all") == descriptors
