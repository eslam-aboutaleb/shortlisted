from __future__ import annotations

import pytest

from app.application.matching.role_expansion import (
    MAX_EXPANDED_TITLES,
    clean_titles,
    expand_role_titles,
)
from app.domain.common.errors import TransientError
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

pytestmark = pytest.mark.unit


async def test_a_model_offers_neighbouring_titles_for_a_role() -> None:
    llm = FakeLLMProvider()
    llm.when(purpose="role_expansion").returns(
        {"titles": ["ML Engineer", "AI Fullstack Engineer", "Forward Deployed Engineer"]}
    )

    titles = await expand_role_titles(llm, "AI engineer")

    assert titles == ("ML Engineer", "AI Fullstack Engineer", "Forward Deployed Engineer")
    assert "AI engineer" in llm.calls_for("role_expansion")[0].rendered


def test_a_title_that_is_really_a_description_is_dropped() -> None:
    long = "Engineer who will work across the whole stack with our data team and customers"
    assert clean_titles(["ML Engineer", long, "", "  ML   Engineer  ", 7, "<b>bold</b>"]) == (
        "ML Engineer",
    )


def test_the_list_is_bounded() -> None:
    assert len(clean_titles([f"Engineer {index}" for index in range(40)])) == MAX_EXPANDED_TITLES


async def test_a_model_failure_is_the_callers_to_handle() -> None:
    llm = FakeLLMProvider()
    llm.when(purpose="role_expansion").raises(TransientError("provider down"))
    with pytest.raises(TransientError):
        await expand_role_titles(llm, "AI engineer")
