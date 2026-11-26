"""Registry boundary behavior; persisted service checks own authorization."""

import asyncio
from dataclasses import replace

import pytest

from app.domain.capabilities import (
    CapabilityDefinition,
    CapabilityRegistry,
    CapabilityScope,
    ExecutionContext,
    ToolOrigin,
)

pytestmark = pytest.mark.unit


def capability(scope=CapabilityScope.READ):
    return CapabilityDefinition(
        name="inspect",
        origin=ToolOrigin.NATIVE,
        scope=scope,
        description="Inspect an owned record",
        parameters_schema={
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
            "additionalProperties": False,
        },
        provider="application",
    )


@pytest.mark.parametrize("args", [{}, {"id": 42}, {"id": "a", "approved": True}])
async def test_schema_validation_prevents_handler_invocation(args):
    calls = []

    async def handler(arguments, context):
        calls.append(arguments)

    registry = CapabilityRegistry()
    registry.register(capability(), handler)
    receipt = await registry.dispatch(
        "inspect", args, ExecutionContext(candidate_id="alice")
    )
    assert receipt.error == "ValueError"
    assert calls == []


async def test_model_or_transport_approval_cannot_replace_persisted_gate():
    async def must_not_run(args, context):
        raise AssertionError("Gate bypassed")

    registry = CapabilityRegistry()
    registry.register(capability(CapabilityScope.MUTATION_GATED), must_not_run)
    result = await registry.dispatch(
        "inspect",
        {"id": "a"},
        ExecutionContext(
            candidate_id="alice", grant_id="forged", metadata={"approved": True}
        ),
    )
    assert result.error == "PermissionError"
    assert registry.as_llm_tools() == []


async def test_revoked_service_authority_blocks_the_next_mutation():
    active = True
    calls = []

    async def authorize(cap, args, context):
        if not active or context.grant_id != "stored-grant":
            raise PermissionError("Revoked")

    async def handler(args, context):
        calls.append(context.candidate_id)
        return {"status": "prepared", "application_id": args["id"]}

    registry = CapabilityRegistry(authorize=authorize)
    registry.register(capability(CapabilityScope.MUTATION_GATED), handler)
    context = ExecutionContext(candidate_id="alice", grant_id="stored-grant")
    first = await registry.dispatch(
        "inspect", {"id": "a"}, context, call_id="receipt-original"
    )
    assert first.call_id == "receipt-original"
    assert first.result["application_id"] == "a"
    active = False
    second = await registry.dispatch("inspect", {"id": "b"}, context)
    assert second.error == "PermissionError"
    assert calls == ["alice"]


async def test_deadline_and_errors_do_not_disclose_provider_credentials():
    async def failure(args, context):
        raise RuntimeError("api_key=super-secret")

    registry = CapabilityRegistry(deadline_seconds=0.01)
    registry.register(capability(), failure)
    result = await registry.dispatch(
        "inspect", {"id": "a"}, ExecutionContext(candidate_id="alice")
    )
    assert result.error == "RuntimeError"
    assert "super-secret" not in str(result)
    registry.unregister("inspect")

    async def stalled(args, context):
        await asyncio.Event().wait()

    registry.register(capability(), stalled)
    result = await registry.dispatch(
        "inspect", {"id": "a"}, ExecutionContext(candidate_id="alice")
    )
    assert result.error == "TimeoutError"


async def test_unknown_identity_and_duplicate_registration_fail_closed():
    async def handler(args, context):
        return args

    registry = CapabilityRegistry()
    registry.register(capability(), handler)
    with pytest.raises(ValueError):
        registry.register(replace(capability(), provider="impostor"), handler)
    assert (
        await registry.dispatch(
            "inspect", {"id": "a"}, ExecutionContext(candidate_id="")
        )
    ).error == "PermissionError"
    assert (
        await registry.dispatch(
            "not_registered", {}, ExecutionContext(candidate_id="alice")
        )
    ).error == "LookupError"
    registry.unregister("inspect")
    assert registry.list_capabilities() == []


@pytest.mark.parametrize(
    "reference", ["https://internal.example/schema", "file:///etc/passwd"]
)
def test_untrusted_tool_schemas_cannot_fetch_external_references(reference):
    definition = replace(
        capability(),
        parameters_schema={"type": "object", "properties": {"id": {"$ref": reference}}},
    )

    async def must_not_run(args, context):
        raise AssertionError("Invalid schema reached execution")

    with pytest.raises(ValueError, match="local JSON Schema"):
        CapabilityRegistry().register(definition, must_not_run)
