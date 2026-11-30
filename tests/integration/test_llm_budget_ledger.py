"""Real SQL reservations with fake transports; never invoke paid providers."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.application.llm_scope import current_budget_scope
from app.config.settings import LLMBudgetSettings, Settings
from app.domain.common.errors import BlockedError
from app.domain.llm_budget import BudgetExceeded, BudgetScope, CostQuote, PriceUnknown
from app.domain.ports import LLMMessage, LLMRequest
from app.infrastructure.db.engine import build_engine
from app.infrastructure.llm.budget import SqlBudgetLedger
from app.infrastructure.llm.gateway import LiteLLMGateway

pytestmark = pytest.mark.integration


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(deep=True)


@pytest.fixture
async def ledger(settings: Settings):
    engine = build_engine(settings)
    yield SqlBudgetLedger(
        engine, LLMBudgetSettings(per_run_usd=10, per_application_usd=10, daily_usd=10)
    )
    await engine.dispose()


async def test_two_workers_respect_daily_cap(ledger):
    candidate = str(uuid.uuid4())

    async def reserve(run):
        return await ledger.reserve(
            BudgetScope(candidate, run),
            CostQuote("fake", Decimal(6), "v1"),
            str(uuid.uuid4()),
        )

    results = await asyncio.gather(reserve("one"), reserve("two"), return_exceptions=True)
    assert sum(isinstance(result, BudgetExceeded) for result in results) == 1
    status = await ledger.status(BudgetScope(candidate))
    assert Decimal(status["reserved"]) == 6
    assert status["denials"] == ["BUDGET_BLOCKED"]


async def test_run_scope_and_application_scope_intersect(ledger):
    candidate = str(uuid.uuid4())
    ledger.limits = LLMBudgetSettings(
        per_run_usd=2, per_application_usd=Decimal(".40"), daily_usd=10
    )
    await ledger.reserve(
        BudgetScope(candidate, "r1", "app"),
        CostQuote("fake", Decimal(".40"), "v1"),
        "one",
    )
    with pytest.raises(BudgetExceeded):
        await ledger.reserve(
            BudgetScope(candidate, "r2", "app"),
            CostQuote("fake", Decimal(".01"), "v1"),
            "two",
        )
    await ledger.reserve(
        BudgetScope(candidate, "run"), CostQuote("fake", Decimal(2), "v1"), "three"
    )
    with pytest.raises(BudgetExceeded):
        await ledger.reserve(
            BudgetScope(candidate, "run"),
            CostQuote("fake", Decimal(".01"), "v1"),
            "four",
        )


async def test_timeout_remains_reserved_and_replay_denied(ledger):
    scope = BudgetScope(str(uuid.uuid4()), "run")
    reservation = await ledger.reserve(scope, CostQuote("fake", Decimal(2), "v1"), "attempt")
    await ledger.reconcile(reservation, None)
    assert (await ledger.status(scope))["unknown_charges"] == 1
    with pytest.raises(BlockedError, match="already reserved"):
        await ledger.reserve(scope, CostQuote("fake", Decimal(2), "v1"), "attempt")
    await ledger.reconcile(reservation, Decimal(".2"))
    assert Decimal((await ledger.status(scope))["reserved"]) == 0


async def test_new_utc_day_and_other_candidates_have_independent_caps(ledger):
    today = datetime(2026, 10, 26, tzinfo=UTC)
    candidate = str(uuid.uuid4())
    await ledger.reserve(
        BudgetScope(candidate, at=today), CostQuote("fake", Decimal(10), "v1"), "one"
    )
    assert (
        Decimal(
            (await ledger.status(BudgetScope(candidate, at=today + timedelta(days=1))))["remaining"]
        )
        == 10
    )
    assert (
        Decimal((await ledger.status(BudgetScope(str(uuid.uuid4()), at=today)))["remaining"]) == 10
    )


class NoopRecorder:
    async def record(self, **kwargs):
        pass


@pytest.mark.parametrize("method", ["complete", "structured", "embed", "embedding_adapter"])
async def test_all_gateway_calls_reserve_before_provider_and_unknown_price_denies(
    method, ledger, settings, monkeypatch
):
    import litellm

    scope = BudgetScope(str(uuid.uuid4()), "run", "application")
    token = current_budget_scope.set(scope)
    calls = []

    async def provider(**kwargs):
        status = await ledger.status(scope)
        assert Decimal(status["reserved"]) > 0
        assert kwargs["num_retries"] == 0
        calls.append(kwargs)
        return {
            "choices": [{"message": {"content": '{"ok":true}'}}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1},
            "data": [{"embedding": [1.0]}],
        }

    monkeypatch.setattr(litellm, "acompletion", provider)
    monkeypatch.setattr(litellm, "aembedding", provider)
    model = settings.llm.model_for(
        "embeddings" if method in {"embed", "embedding_adapter"} else "classification"
    )
    settings.llm.prices = {
        model: {
            "input_per_token": ".00001",
            "output_per_token": ".00002",
            "version": "test-v1",
        }
    }
    gateway = LiteLLMGateway(
        settings,
        budget_ledger=ledger,
        recorder=NoopRecorder(),
        budget_scope=BudgetScope(str(uuid.uuid4()), "cap-test"),
    )
    request = LLMRequest(
        purpose="classification",
        messages=[LLMMessage("user", "hello")],
        prompt_version="v1",
        max_tokens=10,
    )

    async def invoke():
        if method == "embedding_adapter":
            from app.infrastructure.embeddings.litellm_embeddings import LiteLLMEmbeddingProvider

            return await LiteLLMEmbeddingProvider(settings, gateway=gateway).embed_query("hello")
        if method == "embed":
            return await gateway.embed(["hello"])
        if method == "structured":
            return await gateway.complete_structured(
                request, {"type": "object", "required": ["ok"]}
            )
        return await gateway.complete(request)

    try:
        if method in {"embed", "embedding_adapter"}:
            # LiteLLM returns attribute-style embedding responses.
            from types import SimpleNamespace

            async def embeddings(**kwargs):
                return SimpleNamespace(**await provider(**kwargs))

            monkeypatch.setattr(litellm, "aembedding", embeddings)
        await invoke()
        assert len(calls) == 1
        assert Decimal((await ledger.status(scope))["spent"]) == Decimal(".00004")
        settings.llm.prices = {}
        with pytest.raises(PriceUnknown):
            await invoke()
        assert len(calls) == 1
        assert "PRICE_UNKNOWN" in (await ledger.status(scope))["denials"]
    finally:
        current_budget_scope.reset(token)


async def test_gateway_cap_denies_before_network(ledger, settings, monkeypatch):
    import litellm

    calls = []

    async def provider(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(litellm, "acompletion", provider)
    model = settings.llm.model_for("classification")
    settings.llm.prices = {
        model: {"input_per_token": "1", "output_per_token": "1", "version": "v1"}
    }
    gateway = LiteLLMGateway(
        settings,
        budget_ledger=ledger,
        recorder=NoopRecorder(),
        budget_scope=BudgetScope(str(uuid.uuid4()), "cap-test"),
    )
    with pytest.raises(BudgetExceeded):
        await gateway.complete(LLMRequest("classification", [LLMMessage("user", "hi")], "v1"))
    assert calls == []


async def test_gateway_timeout_holds_charge_and_blocks_retry_without_network(
    ledger, settings, monkeypatch
):
    import litellm

    calls = []

    async def provider(**kwargs):
        calls.append(kwargs)
        raise TimeoutError("synthetic accepted request lost its response")

    monkeypatch.setattr(litellm, "acompletion", provider)
    scope = BudgetScope(str(uuid.uuid4()), "ambiguous-run")
    gateway = LiteLLMGateway(
        settings, budget_ledger=ledger, recorder=NoopRecorder(), budget_scope=scope
    )
    request = LLMRequest("classification", [LLMMessage("user", "hi")], "v1", max_tokens=10)
    with pytest.raises(Exception, match=r"provider|synthetic"):
        await gateway.complete(request)
    assert (await ledger.status(scope))["unknown_charges"] == 1
    with pytest.raises(BlockedError):
        await gateway.complete(request)
    assert len(calls) == 1


async def test_model_revocation_blocks_completion_and_embedding_and_records_denial(
    ledger, settings, monkeypatch
):
    import litellm

    from app.domain.connections.capability import (
        ConnectionCapability,
        ConnectionStatus,
        ServiceType,
    )
    from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

    owner, other = str(uuid.uuid4()), str(uuid.uuid4())
    calls = []

    async def completion(**kwargs):
        calls.append(kwargs)
        return {
            "choices": [{"message": {"content": '{"ok":true}'}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }

    async def embedding(**kwargs):
        raise AssertionError("disabled embedding reached the transport")

    monkeypatch.setattr(litellm, "acompletion", completion)
    monkeypatch.setattr(litellm, "aembedding", embedding)
    gateway = LiteLLMGateway(
        settings,
        budget_ledger=ledger,
        recorder=NoopRecorder(),
        budget_scope=BudgetScope(owner, "revocation"),
    )

    def request(key):
        return LLMRequest(
            purpose="classification",
            messages=[LLMMessage("user", "fixture")],
            prompt_version="revocation",
            max_tokens=10,
            metadata={"idempotency_key": key},
        )

    await gateway.complete(request("before"))
    async with SqlAlchemyUnitOfWork(engine=ledger.engine) as uow:
        await uow.repositories.tool_connections.upsert(
            ConnectionCapability(
                ServiceType.MODELS, "Models", ConnectionStatus.DISCONNECTED, enabled=False
            ),
            candidate_id=owner,
        )
        await uow.commit()
    for invoke in (gateway.complete(request("after")), gateway.embed(["fixture"])):
        with pytest.raises(BlockedError) as denied:
            await invoke
        assert denied.value.rule == "USER_DISABLED"
    assert len(calls) == 1
    token = current_budget_scope.set(BudgetScope(other, "other"))
    try:
        await gateway.complete(request("other"))
    finally:
        current_budget_scope.reset(token)
    assert len(calls) == 2
    status = await ledger.status(BudgetScope(owner, "revocation"))
    assert status["denials"] == ["USER_DISABLED"]
    from sqlalchemy import func, select

    from app.infrastructure.db.models import LLMBudgetEntry

    async with ledger.sessions() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(LLMBudgetEntry)
            .where(
                LLMBudgetEntry.candidate_id == owner,
                LLMBudgetEntry.state == "DENIED",
                LLMBudgetEntry.reason == "USER_DISABLED",
            )
        )
        assert count == 2


async def test_a_dead_attempts_unknown_charge_does_not_block_new_attempts(ledger):
    """One crashed attempt must not stop all model work until someone edits the database."""
    from sqlalchemy import text as sql_text

    candidate = str(uuid.uuid4())
    scope = BudgetScope(candidate, "run")
    reservation = await ledger.reserve(scope, CostQuote("fake", Decimal(2), "v1"), "dead")
    await ledger.reconcile(reservation, None)  # the attempt died with its cost unknown
    assert (await ledger.status(scope))["unknown_charges"] == 1

    # The same run is still blocked: that attempt may still be in flight.
    with pytest.raises(BlockedError, match="unknown usage"):
        await ledger.reserve(scope, CostQuote("fake", Decimal(2), "v1"), "same-run")

    # A new attempt later, in another run, goes through once the old one is old
    # enough that nothing can still be running it.
    async with ledger.engine.begin() as connection:
        await connection.execute(
            sql_text(
                "update llm_budget_entries set created_at = created_at - interval '2 hours' "
                "where candidate_id = :candidate"
            ),
            {"candidate": candidate},
        )
    later = await ledger.reserve(
        BudgetScope(candidate, "other"), CostQuote("fake", Decimal(2), "v1"), "later"
    )
    assert later
    # The unknown charge stays visible; it is history, not a lock.
    assert (await ledger.status(BudgetScope(candidate, "other")))["unknown_charges"] == 1


async def test_a_denied_attempt_does_not_hold_its_key(ledger):
    """A denial spent nothing: fix what it named and retry under the same key."""
    candidate = str(uuid.uuid4())
    scope = BudgetScope(candidate, "run")
    ledger.limits = LLMBudgetSettings(per_run_usd=1, per_application_usd=1, daily_usd=1)
    with pytest.raises(BudgetExceeded):
        await ledger.reserve(scope, CostQuote("fake", Decimal(5), "v1"), "retry-me")

    ledger.limits = LLMBudgetSettings(per_run_usd=10, per_application_usd=10, daily_usd=10)
    assert await ledger.reserve(scope, CostQuote("fake", Decimal(5), "v1"), "retry-me")


async def test_an_attempt_that_spent_nothing_does_not_hold_its_key(ledger):
    """A provider that rejected the call cost nothing, so nothing is owed twice."""
    candidate = str(uuid.uuid4())
    scope = BudgetScope(candidate, "run")
    first = await ledger.reserve(scope, CostQuote("fake", Decimal(2), "v1"), "free-failure")
    await ledger.reconcile(first, Decimal(0))
    assert await ledger.reserve(scope, CostQuote("fake", Decimal(2), "v1"), "free-failure")


async def test_a_charge_that_went_through_still_holds_its_key(ledger):
    """Paying twice for one attempt is exactly what the key exists to prevent."""
    candidate = str(uuid.uuid4())
    scope = BudgetScope(candidate, "run")
    first = await ledger.reserve(scope, CostQuote("fake", Decimal(2), "v1"), "paid")
    await ledger.reconcile(first, Decimal("0.25"))
    with pytest.raises(BlockedError, match="already reserved"):
        await ledger.reserve(scope, CostQuote("fake", Decimal(2), "v1"), "paid")


async def test_an_unknown_charge_still_holds_its_key_while_it_could_be_running(ledger):
    candidate = str(uuid.uuid4())
    scope = BudgetScope(candidate, "run")
    first = await ledger.reserve(scope, CostQuote("fake", Decimal(2), "v1"), "uncertain")
    await ledger.reconcile(first, None)
    with pytest.raises(BlockedError, match="already reserved"):
        await ledger.reserve(scope, CostQuote("fake", Decimal(2), "v1"), "uncertain")
