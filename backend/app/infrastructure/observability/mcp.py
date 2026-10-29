"""MCP execution measurements with fixed tool/state labels and no user content."""

from app.application.capabilities.external import TOOLS_BY_NAME
from app.application.capabilities.operations import OperationRecord, OperationState
from app.infrastructure.observability.metrics import _counter, _histogram

MCP_OPERATIONS = _counter(
    "jobagent_mcp_operations_total", "Observed durable execution outcomes", ("tool", "state")
)
MCP_DURATION = _histogram(
    "jobagent_mcp_operation_seconds",
    "MCP handler duration",
    ("tool",),
    (0.1, 1, 5, 15, 60, 180, 540),
)
MCP_QUEUE_WAIT = _histogram(
    "jobagent_mcp_queue_wait_seconds",
    "Time from acceptance to claim",
    ("tool",),
    (0.1, 1, 5, 15, 60, 300, 3600),
)


def observe_operation(record: OperationRecord, state: OperationState, seconds: float) -> None:
    tool = record.tool if record.tool in TOOLS_BY_NAME else "unknown"
    MCP_OPERATIONS.labels(tool=tool, state=state.value).inc()
    MCP_DURATION.labels(tool=tool).observe(max(0, seconds))
    MCP_QUEUE_WAIT.labels(tool=tool).observe(
        max(0, (record.updated_at - record.created_at).total_seconds())
    )
