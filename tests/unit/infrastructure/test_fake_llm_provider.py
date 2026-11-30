"""The scripted LLM provider other tests rely on: its own contract."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.domain.common.errors import (
    NeedsUserActionError,
    PermanentError,
    TransientError,
)
from app.domain.ports import LLMMessage, LLMRequest, LLMResponse, LLMUsage
from app.infrastructure.llm.fakes.fake_llm import (
    FakeEmbeddingProvider,
    FakeLLMProvider,
    ScriptedExchange,
)

pytestmark = pytest.mark.unit


def request(purpose: str = "rate", version: str = "v1") -> LLMRequest:
    return LLMRequest(
        purpose=purpose, messages=[LLMMessage(role="user", content="hi")], prompt_version=version
    )


async def test_an_unscripted_call_gets_the_default_and_is_recorded_with_its_cost() -> None:
    fake = FakeLLMProvider(default_response={"ok": True})

    reply = await fake.complete(request())

    assert reply.parsed == {"ok": True} and reply.model == "fake/rate"
    assert fake.call_count == 1 and fake.calls_for("rate")[0].rendered == "hi"
    assert fake.calls[0].prompt_version == "v1" and fake.calls[0].response is reply
    assert fake.budget_remaining == Decimal("99.999")


async def test_a_string_default_is_parsed_when_it_is_a_json_object() -> None:
    assert (await FakeLLMProvider(default_response='{"a": 1}').complete(request())).parsed == {
        "a": 1
    }
    assert (await FakeLLMProvider(default_response="[1]").complete(request())).parsed is None
    assert (await FakeLLMProvider(default_response="plain").complete(request())).parsed is None
    empty = await FakeLLMProvider().complete(request())
    assert empty.text == "" and empty.parsed is None


async def test_structured_calls_carry_the_schema_on_the_recorded_request() -> None:
    fake = FakeLLMProvider()

    await fake.complete_structured(request(), {"type": "object"})

    assert fake.calls[0].request.response_schema == {"type": "object"}


async def test_scripted_replies_match_purpose_then_version_then_the_queue_wins() -> None:
    fake = FakeLLMProvider()
    fake.when(purpose="rate").returns({"any": 1})
    fake.when(purpose="rate", prompt_version="v2").returns('{"v2": 1}')
    fake.when(purpose="whole").returns(
        LLMResponse(
            text="t",
            parsed=None,
            model="m",
            usage=LLMUsage(),
            finish_reason="stop",
            prompt_version="v",
        )
    )

    assert (await fake.complete(request("rate", "v1"))).parsed == {"any": 1}
    assert (await fake.complete(request("rate", "v2"))).parsed == {"v2": 1}
    assert (await fake.complete(request("whole"))).text == "t"
    fake.script(
        [
            lambda _req: LLMResponse(
                text="q",
                parsed=None,
                model="m",
                usage=LLMUsage(),
                prompt_version="v",
                finish_reason="stop",
            )
        ]
    )
    assert (await fake.complete(request("rate", "v1"))).text == "q"
    assert (await fake.complete(request("rate", "v1"))).parsed == {"any": 1}


async def test_scripted_failures_are_raised_and_recorded() -> None:
    fake = FakeLLMProvider()
    fake.when(purpose="rate").raises(PermanentError("no"))
    with pytest.raises(PermanentError):
        await fake.complete(request())
    assert isinstance(fake.calls[0].error, PermanentError)

    fake.reset()
    assert fake.call_count == 0
    fake.script([TransientError("boom")])
    with pytest.raises(TransientError):
        await fake.complete(request())


async def test_the_named_failure_modes_raise_the_matching_error() -> None:
    cases = [
        ("fail_timeout", TransientError),
        ("fail_malformed_json", PermanentError),
        ("fail_schema_violation", PermanentError),
        ("fail_unsupported", PermanentError),
        ("fail_needs_user", NeedsUserActionError),
    ]
    for method, error in cases:
        fake = FakeLLMProvider()
        getattr(fake, method)(purpose="rate", times=2)
        for _ in range(2):
            with pytest.raises(error):
                await fake.complete(request())
        await fake.complete(request())


async def test_times_repeats_a_handler_and_then_falls_through() -> None:
    fake = FakeLLMProvider(default_response="after")
    fake.when(purpose="rate").returns("first")
    fake.when(purpose="rate").times(2)

    texts = [(await fake.complete(request())).text for _ in range(3)]

    assert texts == ["first", "first", "after"]
    with pytest.raises(RuntimeError):
        fake.when(purpose="never").times(1)


async def test_then_queues_one_reply_per_call_in_either_form() -> None:
    fake = FakeLLMProvider()
    script = fake.when(purpose="rate", prompt_version="v1")
    script.then({"a": 1})
    script.then("raw")
    script.then(
        LLMResponse(
            text="whole",
            parsed=None,
            model="m",
            usage=LLMUsage(),
            prompt_version="v",
            finish_reason="stop",
        )
    )

    replies = [await fake.complete(request()) for _ in range(3)]

    assert [r.text for r in replies] == ['{"a": 1}', "raw", "whole"]
    assert replies[0].parsed == {"a": 1} and replies[1].parsed is None


async def test_an_unreachable_or_exhausted_gateway_is_transient() -> None:
    down = FakeLLMProvider()
    down.reachable = False
    with pytest.raises(TransientError):
        await down.complete(request())
    with pytest.raises(TransientError):
        await down.embed(["x"])
    assert not await down.is_reachable()

    broke = FakeLLMProvider()
    broke.budget_remaining = Decimal("0")
    with pytest.raises(TransientError):
        await broke.complete(request())


async def test_embeddings_are_stable_for_the_same_text_and_can_be_scripted() -> None:
    fake = FakeLLMProvider()
    first, again = await fake.embed(["a", "a"])
    assert first == again and len(first) == 8
    assert fake.calls[0].purpose == "embeddings"

    fake.embeddings = [[1.0], [2.0]]
    assert await fake.embed(["x"]) == [[1.0]]
    assert await fake.embed(["x", "y", "z"]) == [[1.0], [2.0]]


async def test_the_embedding_provider_and_scripted_exchange_are_deterministic() -> None:
    provider = FakeEmbeddingProvider(dimensions=4)

    docs = await provider.embed_documents(["Hello", " hello "])
    query = await provider.embed_query("HELLO")

    assert docs[0] == docs[1] == query and len(query) == 4
    assert provider.calls == ["Hello", " hello ", "HELLO"]
    rate = ScriptedExchange("usd", "egp", Decimal("50")).as_rate(
        datetime(2026, 1, 1, tzinfo=UTC), "test"
    )
    assert rate.rate == Decimal("50") and rate.source == "test"
