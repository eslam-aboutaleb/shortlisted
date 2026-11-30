"""Contract tests every `ATSAdapter` must pass (eng. spec §49, spec §24).

The base class asserts the Protocol shape, not adapter behaviour: an
adapter that cannot satisfy this contract cannot be registered. The
stub suite proves the contract is satisfiable with a trivial
implementation, and the five platform suites prove it against the real
adapters — generic, Greenhouse, Lever, Ashby and Workday.

The shape is the spec §24 vocabulary: `can_handle` decides whether
the adapter claims a URL, `detect_application` whether the page is a
form, `extract_form` maps the DOM to typed fields, and
`fill_field`/`navigate_next`/`detect_submission` execute the agreed
application, one step at a time. `detect_auth_requirement` and
`detect_captcha` feed the interrupt flow and stay on the port.

Filling goes through a `_FakePage`: the adapters resolve controls with
Playwright's locator vocabulary (`get_by_label`, `get_by_role`, ...),
so the double answers that vocabulary and records what was filled. The
page's `content()` serves real markup, so extraction and detection run
against the same HTML a real vendor page would provide.
"""

from __future__ import annotations

from typing import Any

from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    ATSAdapter,
    FieldKind,
    InterruptReason,
)
from app.infrastructure.ats.ashby import AshbyAdapter
from app.infrastructure.ats.generic import GenericATSAdapter
from app.infrastructure.ats.greenhouse import GreenhouseAdapter
from app.infrastructure.ats.lever import LeverAdapter
from app.infrastructure.ats.workable import WorkableAdapter
from app.infrastructure.ats.workday import WorkdayAdapter

#: The spec §24 method vocabulary. A port that loses one of these
#: cannot drive an application flow.
SPEC_24_METHODS: tuple[str, ...] = (
    "can_handle",
    "detect_application",
    "extract_form",
    "fill_field",
    "navigate_next",
    "detect_submission",
    "detect_auth_requirement",
    "detect_captcha",
)

#: A form with one control of every kind the extractor resolves: a
#: text input, a select, a radio group (two controls, one field) and
#: a checkbox, plus the next and submit buttons a multi-step form
#: carries.
_FORM_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Apply - Fake ATS</title></head>
<body>
<main>
  <h1>Senior Backend Engineer</h1>
  <form id="application" method="post" action="/step/2">
    <fieldset>
      <legend>Your details</legend>
      <label for="first_name">First name</label>
      <input id="first_name" name="first_name" type="text" required>
      <label for="employment_type">Employment type</label>
      <select id="employment_type" name="employment_type" required>
        <option value="">Select one</option>
        <option value="full_time">Full-time</option>
        <option value="part_time">Part-time</option>
      </select>
      <fieldset>
        <legend>Work authorization</legend>
        <input id="auth_yes" name="work_authorization" type="radio"
               value="yes" required>
        <label for="auth_yes">Authorized</label>
        <input id="auth_no" name="work_authorization" type="radio" value="no">
        <label for="auth_no">Needs sponsorship</label>
      </fieldset>
      <input id="sponsorship" name="sponsorship" type="checkbox" value="yes">
      <label for="sponsorship">I require visa sponsorship</label>
    </fieldset>
    <button type="submit" id="next">Continue</button>
    <button type="submit" id="submit">Submit application</button>
  </form>
</main>
</body>
</html>
"""


class _FakeLocator:
    """A locator that always resolves and records what it was asked to do."""

    def __init__(
        self,
        page: _FakePage,
        description: str,
        attributes: dict[str, str] | None = None,
    ) -> None:
        self._page = page
        self._description = description
        self._attributes = dict(attributes or {})

    async def count(self) -> int:
        return 1

    async def get_attribute(self, name: str) -> str | None:
        """The attribute the element carries, or `None` when it carries none.

        Playwright answers `None` for an attribute an element does not have,
        and that is what `_fill_locator` reads to tell a combobox from a plain
        input: an element is only a combobox when the markup says so. The page
        hands every locator the attributes it was built with, so a test that
        wants a widget answers for itself and a plain field answers `None`.
        """
        return self._attributes.get(name)

    async def fill(self, value: str) -> None:
        self._page.filled.append((self._description, value))

    async def select_option(self, value: str) -> None:
        self._page.filled.append((self._description, value))

    async def check(self) -> None:
        self._page.filled.append((self._description, "checked"))

    async def uncheck(self) -> None:
        self._page.filled.append((self._description, "unchecked"))

    async def click(self) -> None:
        self._page.filled.append((self._description, "clicked"))


class _FakePage:
    """The page surface the selector strategy (spec §94) probes.

    `content()` serves real markup for extraction and detection; the
    locator methods answer the Playwright vocabulary the adapter uses
    to resolve and fill controls, recording every fill so a test can
    assert the answer reached the page.
    """

    def __init__(
        self,
        html: str = _FORM_HTML,
        *,
        attributes: dict[str, str] | None = None,
    ) -> None:
        self._html = html
        self._attributes = dict(attributes or {})
        self.filled: list[tuple[str, str]] = []

    async def content(self) -> str:
        return self._html

    def get_by_label(self, label: str, *, exact: bool = False) -> _FakeLocator:
        return _FakeLocator(self, f"label:{label}", self._attributes)

    def get_by_role(self, role: str, *, name: str | None = None) -> _FakeLocator:
        return _FakeLocator(self, f"role:{role}:{name or ''}", self._attributes)

    def get_by_placeholder(self, placeholder: str) -> _FakeLocator:
        return _FakeLocator(self, f"placeholder:{placeholder}", self._attributes)

    def get_by_name(self, name: str) -> _FakeLocator:
        return _FakeLocator(self, f"name:{name}", self._attributes)

    def get_by_test_id(self, test_id: str) -> _FakeLocator:
        return _FakeLocator(self, f"testid:{test_id}", self._attributes)

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, f"selector:{selector}", self._attributes)


class TestTheFakeLocatorAnswersAttributesLikePlaywright:
    """`get_attribute` is the seam `_fill_locator` reads to spot a combobox.

    The adapter asks a control for its `role` before typing, because a
    combobox needs a suggestion chosen rather than text typed. Playwright
    answers `None` for an attribute the element does not have, and the double
    has to answer the same way or the plain-field path is never exercised.
    """

    async def test_an_element_without_the_attribute_answers_none(self) -> None:
        page = _FakePage()

        assert await page.get_by_label("First name").get_attribute("role") is None

    async def test_an_element_that_declares_the_attribute_answers_it(self) -> None:
        page = _FakePage(attributes={"role": "combobox"})

        assert await page.get_by_label("Country").get_attribute("role") == "combobox"


class _StubAdapter:
    """The smallest possible `ATSAdapter`."""

    name = "stub"
    host_patterns = ("stub.example.com",)
    capabilities = frozenset({"fill", "navigate"})

    def can_handle(self, url: str) -> bool:
        return "stub.example.com" in url

    async def detect_application(self, page: Any) -> bool:
        return True

    async def detect_auth_requirement(self, page: Any) -> InterruptReason | None:
        return None

    async def detect_captcha(self, page: Any) -> bool:
        return False

    async def extract_form(self, page: Any, *, step_index: int) -> ApplicationForm:
        return ApplicationForm(
            step_index=step_index,
            fields=(
                ApplicationField(
                    field_id="first_name",
                    label="First name",
                    kind=FieldKind.TEXT,
                    required=True,
                ),
            ),
        )

    async def fill_field(self, page: Any, field: ApplicationField, answer: str) -> None:
        return None

    async def fill_unresolved(self, page: Any, field: ApplicationField, answer: str) -> None:
        """The smallest possible fill: nothing to type into."""
        return None

    async def navigate_next(self, page: Any) -> bool:
        return False

    async def submit(self, page: Any) -> bool:
        return False

    async def confirmation_text(self, page: Any) -> str:
        return ""

    async def detect_submission(self, page: Any) -> bool:
        return False


class ATSAdapterContractTests:
    """The shared contract. A subclass sets `adapter`, `url`, `page`."""

    adapter: ATSAdapter
    url: str
    page: Any

    async def test_the_port_declares_the_spec_24_shape(self) -> None:
        for method in SPEC_24_METHODS:
            assert hasattr(ATSAdapter, method), f"ATSAdapter is missing {method}"

    async def test_name_is_a_non_empty_string(self) -> None:
        assert isinstance(self.adapter.name, str)
        assert self.adapter.name

    async def test_host_patterns_is_a_tuple_of_strings(self) -> None:
        assert isinstance(self.adapter.host_patterns, tuple)
        assert all(isinstance(pattern, str) for pattern in self.adapter.host_patterns)

    async def test_capabilities_is_a_frozenset_of_strings(self) -> None:
        assert isinstance(self.adapter.capabilities, frozenset)
        assert all(isinstance(capability, str) for capability in self.adapter.capabilities)

    async def test_can_handle_returns_a_bool(self) -> None:
        assert isinstance(self.adapter.can_handle(self.url), bool)

    async def test_detect_application_returns_a_bool(self) -> None:
        assert isinstance(await self.adapter.detect_application(self.page), bool)

    async def test_detect_auth_requirement_is_an_interrupt_or_none(self) -> None:
        verdict = await self.adapter.detect_auth_requirement(self.page)
        assert verdict is None or isinstance(verdict, InterruptReason)

    async def test_detect_captcha_returns_a_bool(self) -> None:
        assert isinstance(await self.adapter.detect_captcha(self.page), bool)

    async def test_extract_form_returns_an_application_form(self) -> None:
        form = await self.adapter.extract_form(self.page, step_index=0)
        assert isinstance(form, ApplicationForm)
        assert form.step_index == 0

    async def test_fill_field_returns_none(self) -> None:
        field = ApplicationField(
            field_id="first_name",
            label="First name",
            kind=FieldKind.TEXT,
            required=True,
        )
        assert await self.adapter.fill_field(self.page, field, "Ada") is None

    async def test_navigate_next_returns_a_bool(self) -> None:
        assert isinstance(await self.adapter.navigate_next(self.page), bool)

    async def test_detect_submission_returns_a_bool(self) -> None:
        assert isinstance(await self.adapter.detect_submission(self.page), bool)

    async def test_the_port_is_runtime_checkable(self) -> None:
        assert isinstance(self.adapter, ATSAdapter)


class TestStubAdapterSatisfiesTheContract(ATSAdapterContractTests):
    """Proves the contract is satisfiable with a trivial implementation."""

    adapter = _StubAdapter()
    url = "https://stub.example.com/apply"
    page = _FakePage()


# ---------------------------------------------------------------------------
# The five platform adapters
# ---------------------------------------------------------------------------


class TestGenericAdapterSatisfiesTheContract(ATSAdapterContractTests):
    """The heuristic fallback: claims no host, resolves any form."""

    adapter = GenericATSAdapter()
    url = "https://any-vendor.example.com/apply"
    page = _FakePage()

    async def test_claims_no_host_and_falls_back_to_everything(self) -> None:
        assert self.adapter.host_patterns == ()
        assert self.adapter.can_handle(self.url) is False

    async def test_extracts_every_control_kind(self) -> None:
        form = await self.adapter.extract_form(self.page, step_index=0)
        by_id = {field.field_id: field for field in form.fields}
        assert by_id["first_name"].kind is FieldKind.TEXT
        assert by_id["employment_type"].kind is FieldKind.SELECT
        assert by_id["work_authorization"].kind is FieldKind.RADIO
        assert by_id["work_authorization"].radio_options == (
            "Authorized",
            "Needs sponsorship",
        )
        assert by_id["sponsorship"].kind is FieldKind.CHECKBOX


class TestGreenhouseAdapterSatisfiesTheContract(ATSAdapterContractTests):
    """The Greenhouse-hosted form adapter."""

    adapter = GreenhouseAdapter()
    url = "https://boards.greenhouse.io/acme/jobs/123456/apply"
    page = _FakePage()

    async def test_claims_its_own_host_and_no_others(self) -> None:
        assert self.adapter.can_handle(self.url) is True
        assert self.adapter.can_handle("https://acme.lever.co/apply/1") is False


class TestLeverAdapterSatisfiesTheContract(ATSAdapterContractTests):
    """The Lever-hosted form adapter."""

    adapter = LeverAdapter()
    url = "https://acme.lever.co/apply/123456"
    page = _FakePage()

    async def test_claims_its_own_host_and_no_others(self) -> None:
        assert self.adapter.can_handle(self.url) is True
        assert self.adapter.can_handle("https://acme.ashbyhq.com/apply/1") is False


class TestAshbyAdapterSatisfiesTheContract(ATSAdapterContractTests):
    """The Ashby-hosted form adapter."""

    adapter = AshbyAdapter()
    url = "https://acme.ashbyhq.com/apply/123456"
    page = _FakePage()

    async def test_claims_its_own_host_and_no_others(self) -> None:
        assert self.adapter.can_handle(self.url) is True
        assert self.adapter.can_handle("https://acme.myworkdayjobs.com/apply/1") is False

    async def test_promotes_the_test_id_strategy(self) -> None:
        """Ashby stamps data-testid, so it is probed before placeholder."""
        from app.domain.ats.form import ResolutionStrategy

        assert ResolutionStrategy.TEST_ID in self.adapter.SELECTOR_CHAIN
        assert self.adapter.SELECTOR_CHAIN.index(ResolutionStrategy.TEST_ID) < (
            self.adapter.SELECTOR_CHAIN.index(ResolutionStrategy.PLACEHOLDER)
        )


class TestWorkdayAdapterSatisfiesTheContract(ATSAdapterContractTests):
    """The Workday-hosted form adapter."""

    adapter = WorkdayAdapter()
    url = "https://acme.myworkdayjobs.com/apply/123456"
    page = _FakePage()

    async def test_claims_both_workday_hosts(self) -> None:
        assert self.adapter.can_handle(self.url) is True
        assert self.adapter.can_handle("https://acme.workday.com/apply/1") is True
        assert self.adapter.can_handle("https://acme.ashbyhq.com/apply/1") is False

    async def test_treats_vendor_ids_as_unstable(self) -> None:
        """Workday renders ids at request time, so the ID strategy is off."""
        assert self.adapter.ids_are_stable is False


class TestWorkableAdapterSatisfiesTheContract(ATSAdapterContractTests):
    """The Workable-hosted form adapter."""

    adapter = WorkableAdapter()
    url = "https://apply.workable.com/acme/j/ABC1234567/apply/"
    page = _FakePage()

    async def test_claims_its_own_host_and_no_others(self) -> None:
        assert self.adapter.can_handle(self.url) is True
        assert self.adapter.can_handle("https://acme.ashbyhq.com/apply/1") is False
