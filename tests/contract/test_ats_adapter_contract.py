"""Contract tests every `ATSAdapter` must pass (eng. spec §49, spec §24).

The base class asserts the Protocol shape, not adapter behaviour: an
adapter that cannot satisfy this contract cannot be registered. The
stub suite below proves the contract is satisfiable today; Plan 13
extends the file with per-adapter suites against the real platforms.

The shape is the spec §24 vocabulary: `can_handle` decides whether
the adapter claims a URL, `detect_application` whether the page is a
form, `extract_form` maps the DOM to typed fields, and
`fill_field`/`navigate_next`/`detect_submission` execute a
prevalidated plan one step at a time. `detect_auth_requirement` and
`detect_captcha` feed the interrupt flow and stay on the port.
"""

from __future__ import annotations

from typing import Any

from app.domain.common.ids import ApplicationId
from app.domain.ports import (
    ATSAdapter,
    ApplicationField,
    ApplicationForm,
    FieldKind,
    InterruptReason,
)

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
            application_id=ApplicationId("stub-application"),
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

    async def fill_field(
        self, page: Any, field: ApplicationField, answer: str
    ) -> None:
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


class TestStubAdapterSatisfiesTheContract(ATSAdapterContractTests):
    """Proves the contract is satisfiable with a trivial implementation."""

    adapter = _StubAdapter()
    url = "https://stub.example.com/apply"
    page = object()

    async def test_the_port_is_runtime_checkable(self) -> None:
        assert isinstance(self.adapter, ATSAdapter)
