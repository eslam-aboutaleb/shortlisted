"""Measured evidence that a small host can drive the autopilot chain (issue #49).

Deterministic: no model. The budgets are the measurements a host has to fit in.
"""

import json

from app.application.capabilities.external import (
    AUTOPILOT_CHAIN,
    CATALOG,
    HOST_REQUIREMENTS,
    TOOLS_BY_NAME,
)

#: Rough tokens = bytes / 4. A small host with a 16k window must hold the schemas of the
#: chain tools and leave most of the window for the CV, the job and the answers.
MAX_CHAIN_SCHEMA_TOKENS = 3500
MAX_TOOL_SCHEMA_TOKENS = 800
MAX_CHAIN_STEPS = 12


def _tokens(tool) -> int:  # type: ignore[no-untyped-def]
    payload = json.dumps(
        {"name": tool.name, "description": tool.description, "schema": tool.input_schema}
    )
    return len(payload.encode()) // 4


def test_every_chain_step_is_a_real_tool() -> None:
    assert set(AUTOPILOT_CHAIN) <= set(TOOLS_BY_NAME)
    assert len(AUTOPILOT_CHAIN) <= MAX_CHAIN_STEPS


def test_chain_schemas_fit_a_small_context() -> None:
    sizes = {name: _tokens(TOOLS_BY_NAME[name]) for name in AUTOPILOT_CHAIN}
    assert max(sizes.values()) <= MAX_TOOL_SCHEMA_TOKENS, sizes
    assert sum(sizes.values()) <= MAX_CHAIN_SCHEMA_TOKENS, sizes


def test_whole_catalog_is_not_needed_in_one_window() -> None:
    chain = set(AUTOPILOT_CHAIN)
    assert len(chain) < len(CATALOG)


def test_requirements_say_no_server_model_key() -> None:
    assert HOST_REQUIREMENTS["server_model_key_needed"] is False
    assert HOST_REQUIREMENTS["structured_tool_calling"] is True
