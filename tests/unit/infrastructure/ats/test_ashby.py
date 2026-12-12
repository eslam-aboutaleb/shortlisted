"""The Ashby adapter (spec §24, §94).

Ashby apply pages live on `*.ashbyhq.com`. Ashby maintains
`data-testid` on every control, so the adapter's selector
chain promotes `data-testid` ahead of placeholder, name and
id - the vendor knowledge is the chain order, centralised
in the class. Extraction produces the same `ApplicationForm`
contract as the generic adapter.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from tests.fake_ats.server import serve_fake_ats
from tests.unit.infrastructure.ats.conftest import FakePage

from app.domain.ats.form import ResolutionStrategy
from app.domain.ports import ApplicationField, FieldKind
from app.infrastructure.ats.ashby import AshbyAdapter

pytestmark = pytest.mark.unit


def _field(name: str) -> ApplicationField:
    """A field shaped like the extractor would produce it."""
    return ApplicationField(
        field_id=name,
        name=name,
        label=name.replace("_", " ").title(),
        kind=FieldKind.TEXT,
        required=True,
    )


@pytest.fixture
async def fake_ats() -> AsyncIterator[str]:
    """The local fake ATS, on a port no other run can hold."""
    with serve_fake_ats() as base_url:
        yield base_url


async def _page(base_url: str, path: str) -> FakePage:
    async with httpx.AsyncClient() as client:
        response = await client.get(f"{base_url}{path}")
    response.raise_for_status()
    return FakePage(response.text)


class TestAshbyCanHandle:
    async def test_matches_ashby_hosts(self) -> None:
        adapter = AshbyAdapter()
        assert adapter.can_handle("https://jobs.ashbyhq.com/example/123")
        assert adapter.can_handle("https://example.ashbyhq.com/jobs/123")
        assert adapter.can_handle("https://ashbyhq.com/")

    async def test_rejects_other_platforms(self) -> None:
        adapter = AshbyAdapter()
        assert not adapter.can_handle("https://boards.greenhouse.io/jobs/1")
        assert not adapter.can_handle("https://example.lever.co/jobs/1")
        assert not adapter.can_handle("https://example.workday.com/jobs/1")
        assert not adapter.can_handle("https://example.com/apply")


class TestAshbyExtraction:
    async def test_extraction_produces_the_application_form_contract(self, fake_ats: str) -> None:
        form = await AshbyAdapter().extract_form(
            await _page(fake_ats, "/ashby/apply"), step_index=0
        )

        assert form.step_index == 0
        assert form.next_label == "Next"
        assert form.is_final_step is False
        assert [field.field_id for field in form.fields] == [
            "firstName",
            "lastName",
            "emailAddress",
            "phoneNumber",
        ]

    async def test_fields_carry_full_metadata(self, fake_ats: str) -> None:
        form = await AshbyAdapter().extract_form(
            await _page(fake_ats, "/ashby/apply"), step_index=0
        )
        by_id = {field.field_id: field for field in form.fields}

        assert by_id["firstName"].name == "firstName"
        assert by_id["firstName"].label == "First name"
        assert by_id["firstName"].kind is FieldKind.TEXT
        assert by_id["firstName"].required is True
        assert by_id["firstName"].section == "Your information"
        assert by_id["firstName"].selector == "#firstName"
        assert by_id["emailAddress"].kind is FieldKind.EMAIL
        assert by_id["phoneNumber"].kind is FieldKind.PHONE

    async def test_the_confirmation_page_is_detected(self, fake_ats: str) -> None:
        assert (
            await AshbyAdapter().detect_submission(await _page(fake_ats, "/ashby/submitted"))
            is True
        )


class TestAshbySelectorStrategy:
    async def test_the_chain_prefers_data_test_id(self) -> None:
        """Ashby maintains data-testid: it is probed before
        placeholder, name and id."""
        adapter = AshbyAdapter()
        test_id_index = adapter.SELECTOR_CHAIN.index(ResolutionStrategy.TEST_ID)
        assert test_id_index < adapter.SELECTOR_CHAIN.index(ResolutionStrategy.PLACEHOLDER)
        assert test_id_index < adapter.SELECTOR_CHAIN.index(ResolutionStrategy.NAME)

    async def test_a_test_id_resolves_when_labels_miss(self) -> None:
        page = FakePage("<html></html>")
        page.will_find("get_by_test_id", "firstName")
        adapter = AshbyAdapter()
        field = _field("firstName")

        resolution = await adapter.resolve_field(page, field)

        assert resolution.resolved is True
        assert resolution.strategy is ResolutionStrategy.TEST_ID
        assert list(resolution.attempts) == [
            ResolutionStrategy.LABEL,
            ResolutionStrategy.ARIA_ROLE,
            ResolutionStrategy.LABEL_PARTIAL,
            ResolutionStrategy.TEST_ID,
        ]


async def test_overview_opens_only_the_same_postings_application_tab():
    class Overview(FakePage):
        url = "https://jobs.ashbyhq.com/example/posting"

        def __init__(self, html):
            super().__init__(html)
            self.visited = []

        async def goto(self, url, **kwargs):
            self.visited.append(url)
            self._html = '<form><label for="name">Name</label><input id="name"></form>'

    page = Overview(
        '<a href="https://other.example/apply">Apply</a>'
        '<a href="/example/posting/application">Application</a>'
    )
    form = await AshbyAdapter().extract_form(page, step_index=0)
    assert page.visited == [page.url + "/application"]
    assert form.fields[0].label == "Name"


async def test_yes_no_buttons_retain_the_question_and_both_answers():
    page = FakePage(
        '<form><div data-field-path="authorization">'
        '<label for="authorization">Are you authorized to work?</label>'
        '<button data-option="yes">Yes</button><button data-option="no">No</button>'
        '<input type="checkbox" name="authorization"></div></form>'
    )
    form = await AshbyAdapter().extract_form(page, step_index=0)
    field = form.fields[0]
    assert field.label == "Are you authorized to work?"
    assert field.kind is FieldKind.RADIO
    assert field.options == ("Yes", "No")
