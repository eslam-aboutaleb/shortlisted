"""A successful CLI exit alone cannot manufacture a host acknowledgement."""

import json
from types import SimpleNamespace

import pytest

from app.infrastructure.host_bridge import run_codex

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("read_context", [True, False])
async def test_host_must_read_context_and_complete(tmp_path, read_context):
    messages = [{"type": "thread.started", "thread_id": "session-1"}]
    if read_context:
        messages.append(
            {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "tool": "get_dashboard_updates",
                    "status": "completed",
                    "result": {"structured_content": {"status": "succeeded"}},
                    "error": None,
                },
            }
        )
    messages.append(
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Received."}}
    )
    executable = tmp_path / "fake-codex"
    executable.write_text(
        "#!/usr/bin/env python3\nimport sys\nsys.stdin.read()\n"
        + "\n".join(f"print({json.dumps(json.dumps(message))})" for message in messages)
    )
    executable.chmod(0o700)
    config = SimpleNamespace(command=str(executable), cwd=str(tmp_path), timeout_seconds=5)
    if read_context:
        assert await run_codex(config, None, "dashboard data") == ("session-1", "Received.")
    else:
        with pytest.raises(RuntimeError, match="completed response"):
            await run_codex(config, None, "dashboard data")
