"""The LinkedIn browser driver, against a scripted page and context.

The driver's own logic (classifying a sign-in, reading cookies, waiting for a
person) runs for real; only the Playwright page and context it drives are
scripted.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.infrastructure.sources.linkedin import LinkedInBrowser

pytestmark = pytest.mark.unit


class Locator:
    def __init__(
        self, *, visible: bool = True, count: int = 1, text: str = "", fail: bool = False
    ) -> None:
        self.visible, self._count, self.text, self.fail = visible, count, text, fail
        self.filled: list[str] = []
        self.clicked = 0

    @property
    def first(self) -> Locator:
        return self

    async def wait_for(self, **kwargs: Any) -> None:
        if self.fail:
            raise PlaywrightError("no form")
        self.visible = True

    async def fill(self, value: str) -> None:
        self.filled.append(value)

    async def count(self) -> int:
        return self._count

    async def is_visible(self) -> bool:
        return self.visible

    async def click(self) -> None:
        self.clicked += 1

    async def inner_text(self) -> str:
        if self.fail:
            raise PlaywrightError("detached")
        return self.text


class Page:
    def __init__(self) -> None:
        self.url = "https://www.linkedin.com/login"
        self.username = Locator()
        self.password = Locator()
        self.buttons: dict[str, Locator] = {}
        self.errors: dict[str, Locator] = {}
        self.arrive: Any = None
        self.slow = False
        self.evaluated: list[Any] = []
        self.result: Any = {"status": 200, "body": {"ok": True}}

    def locator(self, selector: str) -> Locator:
        if selector.startswith("#error-for-"):
            return self.errors.get(selector[len("#error-for-") :], Locator(count=0))
        return self.password if "password" in selector else self.username

    def get_by_role(self, role: str, *, name: str) -> Locator:
        return self.buttons.get(name, Locator(count=0))

    async def click(self, selector: str) -> None:
        return None

    async def wait_for_url(self, pattern: Any, *, timeout: int) -> None:  # noqa: ASYNC109
        if self.slow:
            raise PlaywrightTimeoutError("slow")
        if self.arrive:
            self.url = self.arrive

    async def evaluate(self, script: str, args: list[Any]) -> Any:
        self.evaluated.append(args)
        return self.result


class Manager:
    def __init__(self, page: Page, cookies: list[dict[str, Any]]) -> None:
        self.page = page
        self.context = SimpleNamespace(cookies=self._cookies)
        self._jar = cookies
        self.log: list[str] = []

    async def _cookies(self, url: str) -> list[dict[str, Any]]:
        return self._jar

    async def navigate(self, url: str) -> None:
        self.log.append(url)

    async def launch(self, **kwargs: Any) -> None:
        self.log.append("launch")

    async def close(self) -> None:
        self.log.append("close")


def driver(page: Page | None = None, cookies: list[dict[str, Any]] | None = None):
    page = page or Page()
    browser = LinkedInBrowser.__new__(LinkedInBrowser)
    browser._manager = Manager(page, [] if cookies is None else cookies)  # type: ignore[assignment]
    return browser, page


async def test_it_opens_navigates_and_closes_the_managed_browser() -> None:
    browser, page = driver()

    await browser.open()
    assert await browser.goto_feed() == page.url
    await browser.close()

    assert browser._manager.log == ["launch", "https://www.linkedin.com/feed/", "close"]  # type: ignore[attr-defined]


async def test_the_session_cookie_and_csrf_token_are_read_from_the_jar() -> None:
    jar = [{"name": "li_at", "value": "x"}, {"name": "JSESSIONID", "value": '"ajax:123"'}]
    browser, _ = driver(cookies=jar)

    assert await browser.li_at_present()
    assert await browser.csrf_token() == "ajax:123"

    empty, _ = driver(cookies=[{"name": "other"}])
    assert not await empty.li_at_present()
    assert await empty.csrf_token() is None


async def test_a_session_cookie_after_the_form_means_signed_in() -> None:
    browser, page = driver(cookies=[{"name": "li_at", "value": "x"}])
    page.arrive = "https://www.linkedin.com/feed/"

    assert await browser.sign_in("a@b.c", "pw") == "signed_in"
    assert page.username.filled == ["a@b.c"] and page.password.filled == ["pw"]


async def test_the_two_step_form_clicks_continue_before_the_password() -> None:
    browser, page = driver()
    page.password.visible = False
    page.buttons["Continue"] = Locator()
    page.arrive = "https://www.linkedin.com/checkpoint/challenge/123"

    assert await browser.sign_in("a@b.c", "pw") == "checkpoint"
    assert page.buttons["Continue"].clicked == 1


async def test_the_sign_in_with_email_button_is_the_fallback_step() -> None:
    browser, page = driver()
    page.password._count = 0
    page.buttons["Sign in with email"] = Locator()

    await browser.sign_in("a@b.c", "pw")

    assert page.buttons["Sign in with email"].clicked == 1


async def test_a_page_without_a_usable_form_is_a_checkpoint() -> None:
    browser, page = driver()
    page.username.fail = True

    assert await browser.sign_in("a@b.c", "pw") == "checkpoint"


async def test_a_wrong_credentials_message_is_rejected() -> None:
    browser, page = driver()
    page.slow = True
    page.errors["password"] = Locator(text="That's not the right password")

    assert await browser.sign_in("a@b.c", "pw") == "rejected"


async def test_an_unreadable_error_or_an_unknown_page_is_a_checkpoint() -> None:
    browser, page = driver()
    page.errors["password"] = Locator(fail=True)
    assert await browser.sign_in("a@b.c", "pw") == "checkpoint"

    other, plain = driver()
    plain.errors["username"] = Locator(text="   ")
    assert await other.sign_in("a@b.c", "pw") == "checkpoint"


async def test_a_voyager_call_runs_in_the_page_and_returns_status_and_body() -> None:
    browser, page = driver()

    assert await browser.fetch_json("https://www.linkedin.com/voyager/x", csrf="c") == (
        200,
        {"ok": True},
    )
    assert page.evaluated == [["https://www.linkedin.com/voyager/x", "c"]]
    page.result = {}
    assert await browser.fetch_json("u", csrf="c") == (0, None)


async def test_waiting_for_a_person_ends_when_the_cookie_lands_or_time_runs_out() -> None:
    jar: list[dict[str, Any]] = []
    browser, _ = driver(cookies=jar)
    sleeps: list[float] = []

    async def sleeper(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            jar.append({"name": "li_at"})

    assert await browser.wait_for_sign_in(timeout_seconds=100, poll_seconds=1, sleeper=sleeper)
    assert sleeps == [1, 1]

    waiting, _ = driver()
    ticks = iter([0.0, 1.0, 5.0])
    assert not await waiting.wait_for_sign_in(
        timeout_seconds=3, poll_seconds=1, sleeper=sleeper, clock=lambda: next(ticks)
    )
