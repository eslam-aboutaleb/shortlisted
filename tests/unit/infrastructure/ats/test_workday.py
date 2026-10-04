"""The Workday adapter (spec §24, §94).

Workday apply pages live on `*.workday.com` and
`*.myworkdayjobs.com`. Workday renders element ids at
request time, so they are never stable selectors: the
adapter disables the ID strategy entirely and prefers
Workday's own stable attribute, `data-automation-id`.
Extraction produces the same `ApplicationForm` contract
as the generic adapter.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from app.domain.ats.form import ResolutionStrategy
from app.domain.ports import ApplicationField, FieldKind
from app.infrastructure.ats.workday import WorkdayAdapter

from tests.fake_ats.server import serve_fake_ats
from tests.unit.infrastructure.ats.conftest import FakePage, free_port

pytestmark = pytest.mark.unit


@pytest.fixture
async def fake_ats() -> AsyncIterator[str]:
    """The local fake ATS, on a port no other run can hold."""
    with serve_fake_ats(free_port()) as base_url:
        yield base_url


async def _page(base_url: str, path: str) -> FakePage:
    async with httpx.AsyncClient() as client:
        response = await client.get(f"{base_url}{path}")
    response.raise_for_status()
    return FakePage(response.text)


def _field(name: str, automation_id: str) -> ApplicationField:
    """A field shaped like the extractor would produce it:
    a generated id, and the stable automation id in metadata."""
    return ApplicationField(
        field_id=f"w{automation_id}0a1b2c3d4",
        name=name,
        label=name.replace("_", " ").title(),
        kind=FieldKind.TEXT,
        required=True,
        metadata={"automation_id": automation_id},
    )


class TestWorkdayCanHandle:
    async def test_matches_workday_hosts(self) -> None:
        adapter = WorkdayAdapter()
        assert adapter.can_handle("https://example.workday.com/jobs/123")
        assert adapter.can_handle("https://myworkdayjobs.com/example/123")
        assert adapter.can_handle("https://wd5.myworkdayjobs.com/example/1")

    async def test_rejects_other_platforms(self) -> None:
        adapter = WorkdayAdapter()
        assert not adapter.can_handle("https://boards.greenhouse.io/jobs/1")
        assert not adapter.can_handle("https://example.lever.co/jobs/1")
        assert not adapter.can_handle("https://example.ashbyhq.com/jobs/1")
        assert not adapter.can_handle("https://example.com/apply")


class TestWorkdayExtraction:
    async def test_extraction_produces_the_application_form_contract(
        self, fake_ats: str
    ) -> None:
        form = await WorkdayAdapter().extract_form(
            await _page(fake_ats, "/workday/apply"), step_index=0
        )

        assert form.step_index == 0
        assert form.submit_label == "Submit"
        assert form.is_final_step is True
        assert form.has_file_input is True
        assert [field.field_id for field in form.fields] == [
            "w0a1b2c3d4",
            "w5f6e7d8c9",
            "w8a9b0c1d2",
            "w3e4f5a6b7",
        ]

    async def test_generated_ids_are_never_selectors(self, fake_ats: str) -> None:
        form = await WorkdayAdapter().extract_form(
            await _page(fake_ats, "/workday/apply"), step_index=0
        )

        assert all(field.selector is None for field in form.fields)

    async def test_the_automation_id_is_preserved(self, fake_ats: str) -> None:
        form = await WorkdayAdapter().extract_form(
            await _page(fake_ats, "/workday/apply"), step_index=0
        )
        by_name = {field.name: field for field in form.fields}

        assert by_name["firstName"].label == "First name"
        assert by_name["firstName"].kind is FieldKind.TEXT
        assert by_name["firstName"].required is True
        assert by_name["firstName"].metadata["automation_id"] == "firstName"
        assert by_name["lastName"].metadata["automation_id"] == "lastName"
        assert by_name["email"].kind is FieldKind.EMAIL
        assert by_name["resume"].kind is FieldKind.FILE
        assert by_name["resume"].metadata["accept"] == ".pdf"

    async def test_the_confirmation_page_is_detected(self, fake_ats: str) -> None:
        assert (
            await WorkdayAdapter().detect_submission(
                await _page(fake_ats, "/workday/submitted")
            )
            is True
        )


class TestWorkdaySelectorStrategy:
    async def test_the_id_strategy_is_disabled(self) -> None:
        """Workday renders ids at request time: the chain
        never builds an id selector."""
        adapter = WorkdayAdapter()
        assert adapter.ids_are_stable is False
        assert ResolutionStrategy.ID in adapter.SELECTOR_CHAIN  # considered...
        page = FakePage("<html></html>")
        page.will_find("locator", "#w0a1b2c3d4")

        resolution = adapter.resolve_field(page, _field("firstName", "firstName"))

        # ...but skipped, because the ids are not stable.
        assert ResolutionStrategy.ID not in resolution.attempts

    async def test_the_automation_id_resolves_when_labels_miss(self) -> None:
        page = FakePage("<html></html>")
        page.will_find("locator", "[data-automation-id='firstName']")
        adapter = WorkdayAdapter()

        resolution = adapter.resolve_field(page, _field("firstName", "firstName"))

        assert resolution.resolved is True
        assert resolution.strategy is ResolutionStrategy.AUTOMATION_ID
        assert resolution.selector == "[data-automation-id='firstName']"
        assert list(resolution.attempts) == [
            ResolutionStrategy.LABEL,
            ResolutionStrategy.ARIA_ROLE,
            ResolutionStrategy.LABEL_PARTIAL,
            ResolutionStrategy.AUTOMATION_ID,
        ]
