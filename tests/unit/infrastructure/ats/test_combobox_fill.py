"""An autocomplete takes a chosen suggestion, never just typed text."""

from __future__ import annotations

import pytest

from app.domain.common.errors import PermanentError
from app.infrastructure.ats.base import _fill_combobox


class _Option:
    def __init__(self, text: str, log: list[str]) -> None:
        self._text, self._log = text, log

    async def inner_text(self) -> str:
        return self._text

    async def click(self) -> None:
        self._log.append(f"click:{self._text}")


class _Options:
    def __init__(self, texts: list[str], log: list[str]) -> None:
        self._items = [_Option(t, log) for t in texts]
        self.first = self

    async def wait_for(self, **_: object) -> None:
        if not self._items:
            raise TimeoutError

    async def count(self) -> int:
        return len(self._items)

    def nth(self, index: int) -> _Option:
        return self._items[index]


class _Page:
    def __init__(self, options: _Options) -> None:
        self._options = options

    def get_by_role(self, role: str) -> _Options:
        assert role == "option"
        return self._options


class _Box:
    def __init__(self, texts: list[str]) -> None:
        self.log: list[str] = []
        self.page = _Page(_Options(texts, self.log))

    async def click(self) -> None: ...

    async def fill(self, text: str) -> None: ...

    async def press_sequentially(self, text: str, delay: int = 0) -> None:
        self.log.append(f"type:{text}")


async def test_the_matching_suggestion_is_clicked() -> None:
    box = _Box(["Cairo, Governorate", "Cairo, Cairo, Egypt"])
    await _fill_combobox(box, "Cairo, Egypt")
    assert box.log == ["type:Cairo", "click:Cairo, Governorate"]


async def test_an_exact_suggestion_wins_over_a_partial_one() -> None:
    box = _Box(["Cairo, Governorate", "Cairo, Egypt"])
    await _fill_combobox(box, "Cairo, Egypt")
    assert box.log[-1] == "click:Cairo, Egypt"


async def test_no_matching_suggestion_is_refused() -> None:
    with pytest.raises(PermanentError):
        await _fill_combobox(_Box(["Lagos"]), "Cairo, Egypt")


async def test_no_suggestion_at_all_is_refused() -> None:
    with pytest.raises(PermanentError):
        await _fill_combobox(_Box([]), "Cairo, Egypt")
