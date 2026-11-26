"""Operation identity, replay protection, ownership and cancellation semantics."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.application.capabilities.external import ErrorCode, ToolError
from app.application.capabilities.operations import (
    InMemoryOperationStore,
    OperationService,
    OperationState,
)

T0 = datetime(2026, 10, 28, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


def _service(clock: Clock | None = None) -> tuple[OperationService, Clock]:
    clock = clock or Clock()
    return OperationService(InMemoryOperationStore(), now=clock), clock


async def test_identical_retry_returns_the_original_operation() -> None:
    service, _ = _service()
    first, replayed_first = await service.start(
        "alice", "search_jobs", "k1", {"query": "python"}
    )
    again, replayed = await service.start(
        "alice", "search_jobs", "k1", {"query": "python"}
    )
    assert (replayed_first, replayed) == (False, True)
    assert again.id == first.id


async def test_argument_order_does_not_change_identity() -> None:
    service, _ = _service()
    a, _ = await service.start("alice", "t", "k", {"x": 1, "y": 2})
    b, replayed = await service.start("alice", "t", "k", {"y": 2, "x": 1})
    assert replayed and a.id == b.id


async def test_same_key_with_changed_payload_is_a_conflict_and_keeps_the_original() -> (
    None
):
    service, _ = _service()
    first, _ = await service.start("alice", "search_jobs", "k1", {"query": "python"})
    with pytest.raises(ToolError) as caught:
        await service.start("alice", "search_jobs", "k1", {"query": "go"})
    assert caught.value.code is ErrorCode.CONFLICT
    assert (await service.get("alice", first.id)).input_hash == first.input_hash


async def test_concurrent_duplicate_starts_create_exactly_one_operation() -> None:
    service, _ = _service()
    results = await asyncio.gather(
        *(service.start("alice", "search_jobs", "same", {"q": 1}) for _ in range(25))
    )
    assert len({record.id for record, _ in results}) == 1
    assert sum(1 for _, replayed in results if not replayed) == 1


async def test_keys_are_scoped_per_principal_and_tool() -> None:
    service, _ = _service()
    a, _ = await service.start("alice", "t", "k", {})
    b, _ = await service.start("bob", "t", "k", {})
    c, _ = await service.start("alice", "other", "k", {})
    assert len({a.id, b.id, c.id}) == 3


async def test_key_can_be_reused_only_after_the_retention_window() -> None:
    service, clock = _service()
    first, _ = await service.start("alice", "t", "k", {"v": 1})
    await service.transition("alice", first.id, OperationState.RUNNING)
    await service.transition("alice", first.id, OperationState.SUCCEEDED)
    clock.now = T0 + timedelta(hours=25)
    second, replayed = await service.start("alice", "t", "k", {"v": 2})
    assert not replayed and second.id != first.id


@pytest.mark.parametrize("key", ["", "x" * 129])
async def test_idempotency_key_is_required_and_bounded(key: str) -> None:
    service, _ = _service()
    with pytest.raises(ToolError) as caught:
        await service.start("alice", "t", key, {})
    assert caught.value.code is ErrorCode.INVALID_ARGUMENTS


async def test_another_principals_operation_looks_missing() -> None:
    service, _ = _service()
    record, _ = await service.start("alice", "t", "k", {})
    for call in (service.get, service.cancel):
        with pytest.raises(ToolError) as caught:
            await call("mallory", record.id)
        assert caught.value.code is ErrorCode.NOT_FOUND
    assert "alice" not in str(record.view())


async def test_state_machine_rejects_illegal_and_terminal_transitions() -> None:
    service, _ = _service()
    record, _ = await service.start("alice", "t", "k", {})
    with pytest.raises(ToolError):
        await service.transition(
            "alice", record.id, OperationState.SUCCEEDED
        )  # queued -> done
    await service.transition("alice", record.id, OperationState.RUNNING)
    done = await service.transition(
        "alice", record.id, OperationState.SUCCEEDED, result={"jobs": 3}
    )
    assert done.result == {"jobs": 3}
    with pytest.raises(ToolError) as caught:
        await service.transition("alice", record.id, OperationState.RUNNING)
    assert caught.value.code is ErrorCode.CONFLICT


async def test_cancelling_a_queued_operation_stops_it_immediately() -> None:
    service, _ = _service()
    record, _ = await service.start("alice", "t", "k", {})
    outcome = await service.cancel("alice", record.id)
    assert outcome["state"] == "cancelled" and outcome["stopped"] is True


async def test_cancelling_a_running_operation_only_requests_cancellation() -> None:
    service, _ = _service()
    record, _ = await service.start("alice", "t", "k", {})
    await service.transition("alice", record.id, OperationState.RUNNING)
    outcome = await service.cancel("alice", record.id)
    assert outcome["state"] == "running"
    assert outcome["cancel_requested"] is True and outcome["stopped"] is False


async def test_cancelling_a_finished_operation_preserves_its_result() -> None:
    service, _ = _service()
    record, _ = await service.start("alice", "t", "k", {})
    await service.transition("alice", record.id, OperationState.RUNNING)
    await service.transition(
        "alice", record.id, OperationState.SUCCEEDED, result={"ok": True}
    )
    outcome = await service.cancel("alice", record.id)
    assert outcome["state"] == "succeeded" and outcome["result"] == {"ok": True}


async def test_stale_writer_loses_the_compare_and_set() -> None:
    service, _ = _service()
    record, _ = await service.start("alice", "t", "k", {})
    results = await asyncio.gather(
        service.transition("alice", record.id, OperationState.RUNNING),
        service.transition("alice", record.id, OperationState.RUNNING),
        return_exceptions=True,
    )
    wins = [r for r in results if not isinstance(r, Exception)]
    assert len(wins) >= 1
    assert (await service.get("alice", record.id)).state is OperationState.RUNNING


@pytest.mark.parametrize(
    "state", [OperationState.QUEUED, OperationState.RUNNING, OperationState.UNCERTAIN]
)
async def test_expired_active_or_uncertain_work_cannot_be_repeated(state):
    service, clock = _service()
    first, _ = await service.start("alice", "t", "k", {})
    if state is not OperationState.QUEUED:
        await service.transition("alice", first.id, OperationState.RUNNING)
    if state is OperationState.UNCERTAIN:
        await service.transition("alice", first.id, state)
        assert (await service.cancel("alice", first.id))["stopped"] is False
    clock.now = T0 + timedelta(days=5)
    again, replayed = await service.start("alice", "t", "k", {})
    assert replayed and again.id == first.id


async def test_cancellation_revision_prevents_stale_worker_from_erasing_request():
    from dataclasses import replace

    store = InMemoryOperationStore()
    service = OperationService(store)
    first, _ = await service.start("alice", "t", "k", {})
    stale = await service.transition("alice", first.id, OperationState.RUNNING)
    await service.cancel("alice", first.id)
    assert not await store.save(
        replace(stale, state=OperationState.SUCCEEDED, revision=stale.revision + 1),
        expected_revision=stale.revision,
    )
    assert (await service.get("alice", first.id)).cancel_requested is True


async def test_uncertain_effect_is_not_a_retryable_failure():
    from app.application.capabilities.external import failure

    assert (
        failure(ErrorCode.UNCERTAIN_OUTCOME, "Reconcile first.")["error"]["retryable"]
        is False
    )


async def test_refreshing_trusted_oauth_authority_does_not_change_client_replay_identity():
    service = OperationService(InMemoryOperationStore())
    first, _ = await service.start(
        "alice",
        "search_jobs",
        "k",
        {
            "query": "Python",
            "_mcp_authority": {"kind": "oauth", "token_expires_at": "first"},
        },
    )
    replay, repeated = await service.start(
        "alice",
        "search_jobs",
        "k",
        {
            "query": "Python",
            "_mcp_authority": {"kind": "oauth", "token_expires_at": "later"},
        },
    )
    assert repeated and replay.id == first.id
    assert (
        replay.arguments == first.arguments
    )  # Accepted work retains its original authority.


async def test_cancellation_after_an_effect_retains_its_checkpoint_receipt():
    from app.application.capabilities.delivery import (
        OperationCancelledError,
        OperationContext,
    )

    store = InMemoryOperationStore()
    service = OperationService(store)
    accepted, _ = await service.start("alice", "tailor_resume", "receipt", {})
    running = await service.transition("alice", accepted.id, OperationState.RUNNING)
    await service.cancel("alice", accepted.id)
    context = OperationContext(store, running)
    with pytest.raises(OperationCancelledError):
        await context.checkpoint({"artifact_id": "already-saved-owned-artifact"})
    assert (await service.get("alice", accepted.id)).result == {
        "artifact_id": "already-saved-owned-artifact"
    }


async def test_revocation_after_an_effect_retains_its_checkpoint_receipt():
    from app.application.capabilities.delivery import OperationContext

    store = InMemoryOperationStore()
    service = OperationService(store)
    accepted, _ = await service.start("alice", "tailor_resume", "receipt", {})
    running = await service.transition("alice", accepted.id, OperationState.RUNNING)

    async def revoked(record):
        raise ToolError(ErrorCode.FORBIDDEN, "Grant was revoked.")

    context = OperationContext(store, running, revoked)
    with pytest.raises(ToolError):
        await context.checkpoint({"artifact_id": "already-saved-owned-artifact"})
    assert (await service.get("alice", accepted.id)).result == {
        "artifact_id": "already-saved-owned-artifact"
    }


async def test_cancellation_revision_race_preserves_both_receipt_and_stop_request():
    from app.application.capabilities.delivery import (
        OperationCancelledError,
        OperationContext,
    )

    class RacingStore(InMemoryOperationStore):
        raced = False

        async def save(self, record, *, expected_revision):
            if record.result and not self.raced:
                self.raced = True
                await OperationService(self).cancel(record.principal, record.id)
                return False
            return await super().save(record, expected_revision=expected_revision)

    store = RacingStore()
    service = OperationService(store)
    accepted, _ = await service.start("alice", "tailor_resume", "receipt", {})
    running = await service.transition("alice", accepted.id, OperationState.RUNNING)
    with pytest.raises(OperationCancelledError):
        await OperationContext(store, running).checkpoint({"artifact_id": "saved"})
    final = await service.get("alice", accepted.id)
    assert (
        store.raced
        and final.cancel_requested
        and final.result == {"artifact_id": "saved"}
    )
