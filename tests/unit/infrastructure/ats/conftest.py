"""Playwright doubles for the ATS adapter tests.

The adapters talk to a page through a small, well-defined slice of
Playwright's async API: `content()`, the `get_by_*` locator factories
and `locator()`, and the locator actions (`fill`, `check`, `uncheck`,
`select_option`, `click`). `FakePage` implements exactly that slice
over a fixed HTML document and records every resolution attempt and
every action, so tests assert the selector strategy's order and the
fill path's effects without a browser.

Hit counts are scripted with `will_find`: a locator that was not
scripted misses, exactly like a locator for a control that is not on
the page. A test that scripts nothing gets an empty page.
"""

from __future__ import annotations

from typing import Any


class FakeLocator:
    """A Playwright locator double that records every action."""

    def __init__(self, page: FakePage, description: str, hits: int) -> None:
        self._page = page
        self._description = description
        self._hits = hits

    async def count(self) -> int:
        """Async because Playwright's `Locator.count()` is a coroutine."""
        return self._hits

    def nth(self, index: int) -> FakeLocator:
        """One element of a multi-hit locator, like Playwright's `nth`."""
        return FakeLocator(
            self._page,
            f"{self._description}.nth({index})",
            1 if index < self._hits else 0,
        )

    async def evaluate(self, script: str) -> Any:
        """The scripted accessible label, standing in for the DOM read."""
        return self._page.label_of(self._description)

    async def get_attribute(self, name: str) -> str | None:
        """The scripted attribute value, or None like a missing attribute."""
        return self._page.attribute_of(self._description, name)

    async def is_visible(self) -> bool:
        return self._hits > 0

    async def fill(self, value: str) -> None:
        self._page.record("fill", self._description, value)

    async def check(self) -> None:
        self._page.record("check", self._description, None)

    async def uncheck(self) -> None:
        self._page.record("uncheck", self._description, None)

    async def select_option(self, value: str) -> None:
        self._page.record("select_option", self._description, value)

    async def click(self) -> None:
        self._page.record("click", self._description, None)


class FakePage:
    """A Playwright page double over a fixed HTML document."""

    def __init__(self, html: str) -> None:
        self._html = html
        #: `(method, key)` for every locator factory call, in order.
        self.attempts: list[tuple[str, str]] = []
        #: `(action, target, value)` for every locator action, in order.
        self.actions: list[tuple[str, str, Any]] = []
        self._hits: dict[tuple[str, str], int] = {}
        self._labels: dict[tuple[str, str], str | None] = {}

    async def content(self) -> str:
        return self._html

    def will_find(self, method: str, key: str, *, count: int = 1) -> None:
        """Script a locator factory to hit `count` controls."""
        self._hits[(method, key)] = count

    def record(self, action: str, target: str, value: Any) -> None:
        self.actions.append((action, target, value))

    def will_radio(self, group_selector: str, options: list[tuple[str, str]]) -> None:
        """Script a named radio group: (label, value) per option, in DOM order."""
        self._hits[("locator", group_selector)] = len(options)
        for index, (label, value) in enumerate(options):
            self._labels[(f"{group_selector}.nth({index})", "label")] = label
            self._labels[(f"{group_selector}.nth({index})", "value")] = value

    def label_of(self, description: str) -> str:
        return self._labels.get((description, "label"), "") or ""

    def attribute_of(self, description: str, name: str) -> str | None:
        return self._labels.get((description, name))

    def get_by_label(self, label: str, *, exact: bool = True) -> FakeLocator:
        key = label if exact else f"~{label}"
        self.attempts.append(("get_by_label", key))
        description = f"get_by_label({label!r})"
        return FakeLocator(self, description, self._hits.get(("get_by_label", key), 0))

    def get_by_role(self, role: str, *, name: str | None = None) -> FakeLocator:
        key = role if name is None else f"{role}:{name}"
        self.attempts.append(("get_by_role", key))
        if name is None:
            description = f"get_by_role({role!r})"
        else:
            description = f"get_by_role({role!r}, name={name!r})"
        return FakeLocator(self, description, self._hits.get(("get_by_role", key), 0))

    def get_by_placeholder(self, placeholder: str) -> FakeLocator:
        self.attempts.append(("get_by_placeholder", placeholder))
        description = f"get_by_placeholder({placeholder!r})"
        return FakeLocator(
            self, description, self._hits.get(("get_by_placeholder", placeholder), 0)
        )

    def get_by_name(self, name: str) -> FakeLocator:
        self.attempts.append(("get_by_name", name))
        description = f"get_by_name({name!r})"
        return FakeLocator(self, description, self._hits.get(("get_by_name", name), 0))

    def get_by_test_id(self, test_id: str) -> FakeLocator:
        self.attempts.append(("get_by_test_id", test_id))
        description = f"get_by_test_id({test_id!r})"
        return FakeLocator(
            self, description, self._hits.get(("get_by_test_id", test_id), 0)
        )

    def locator(self, selector: str) -> FakeLocator:
        self.attempts.append(("locator", selector))
        return FakeLocator(self, selector, self._hits.get(("locator", selector), 0))


#: One form control of each kind the fake ATS serves, in one document.
FORM_HTML = """<!doctype html>
<html lang="en">
<body>
<main>
  <form id="application" method="post" action="/step/2">
    <fieldset>
      <legend>Step 1 of 2: Your details</legend>
      <label for="first_name">First name</label>
      <input id="first_name" name="first_name" type="text" required>
    </fieldset>
    <button type="submit" id="next">Continue</button>
  </form>
</main>
</body>
</html>
"""


# There is deliberately no `free_port()` helper here. It probes `:0`, reads
# the port back, then closes the socket before the port is used, so another
# process can take it in between — the caller then loses the race at bind.
# `serve_fake_ats()` binds `:0` itself and returns the port it really bound,
# which makes the bind the only claim point.
