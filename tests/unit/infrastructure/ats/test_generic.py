"""The generic adapter: heuristic extraction for any form (spec §24).

The generic adapter is the fallback: it is used only when no
specific adapter claims the URL. It carries no vendor knowledge
beyond what every HTML form shares, so its extraction is the
baseline every platform adapter must match.

The tests run against the local fake ATS (`tests/fake_ats/
server.py`): the same markup a browser test drives, fetched over
loopback and parsed without a browser. The fake's two-step form
deliberately includes every control kind the extractor must
handle - text inputs, a file upload, a number, a select, a
checkbox, a textarea - plus one question the system must not
guess.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from tests.fake_ats.server import serve_fake_ats
from tests.unit.infrastructure.ats.conftest import FakePage

from app.domain.ports import FieldKind
from app.infrastructure.ats.generic import GenericATSAdapter

pytestmark = pytest.mark.unit


@pytest.fixture
async def fake_ats() -> AsyncIterator[str]:
    """The local fake ATS, on a port no other run can hold."""
    with serve_fake_ats() as base_url:
        yield base_url


async def _page(base_url: str, path: str) -> FakePage:
    """Fetch one fake ATS page and wrap it in the page double."""
    async with httpx.AsyncClient() as client:
        response = await client.get(f"{base_url}{path}")
    response.raise_for_status()
    return FakePage(response.text)


class TestGenericAdapterIdentity:
    async def test_the_generic_adapter_claims_no_host(self) -> None:
        """The registry falls back to it precisely because it
        never claims a URL on its own."""
        adapter = GenericATSAdapter()
        assert adapter.name == "generic"
        assert adapter.host_patterns == ()
        assert not adapter.can_handle("https://any.example.com/apply")

    async def test_it_detects_the_fake_ats_forms(self, fake_ats: str) -> None:
        adapter = GenericATSAdapter()
        assert await adapter.detect_application(await _page(fake_ats, "/")) is True
        assert (
            await adapter.detect_application(await _page(fake_ats, "/step/2")) is True
        )


class TestStepOneExtraction:
    async def test_step_one_extracts_the_identity_fields(self, fake_ats: str) -> None:
        form = await GenericATSAdapter().extract_form(
            await _page(fake_ats, "/"), step_index=0
        )

        assert form.step_index == 0
        assert form.next_label == "Continue"
        assert form.submit_label is None
        assert form.is_final_step is False
        assert form.has_file_input is False
        assert [field.field_id for field in form.fields] == [
            "first_name",
            "last_name",
            "email",
            "phone",
        ]

    async def test_step_one_carries_full_field_metadata(self, fake_ats: str) -> None:
        form = await GenericATSAdapter().extract_form(
            await _page(fake_ats, "/"), step_index=0
        )
        first_name = form.fields[0]

        assert first_name.name == "first_name"
        assert first_name.label == "First name"
        assert first_name.kind is FieldKind.TEXT
        assert first_name.input_type == "text"
        assert first_name.required is True
        assert first_name.section == "Step 1 of 2: Your details"
        assert first_name.page_step == 0
        assert first_name.confidence == 1.0
        assert first_name.selector == "#first_name"
        assert first_name.needs_user_review is False

    async def test_the_email_and_phone_kinds_are_detected(self, fake_ats: str) -> None:
        form = await GenericATSAdapter().extract_form(
            await _page(fake_ats, "/"), step_index=0
        )
        by_id = {field.field_id: field for field in form.fields}

        assert by_id["email"].kind is FieldKind.EMAIL
        assert by_id["email"].input_type == "email"
        assert by_id["phone"].kind is FieldKind.PHONE
        assert by_id["phone"].input_type == "tel"
        assert by_id["phone"].required is False


class TestStepTwoExtraction:
    async def test_step_two_extracts_every_control_kind(self, fake_ats: str) -> None:
        form = await GenericATSAdapter().extract_form(
            await _page(fake_ats, "/step/2"), step_index=1
        )

        assert form.step_index == 1
        assert form.submit_label == "Submit application"
        assert form.next_label is None
        assert form.is_final_step is True
        assert form.has_file_input is True
        assert [field.field_id for field in form.fields] == [
            "resume",
            "years_python",
            "employment_type",
            "sponsorship",
            "referral",
            "cover_note",
        ]

    async def test_the_file_input_is_a_file_field(self, fake_ats: str) -> None:
        form = await GenericATSAdapter().extract_form(
            await _page(fake_ats, "/step/2"), step_index=1
        )
        resume = form.fields[0]

        assert resume.kind is FieldKind.FILE
        assert resume.input_type == "file"
        assert resume.required is True
        assert resume.metadata["accept"] == ".pdf,.docx"

    async def test_a_number_input_is_textual_with_its_bounds(
        self, fake_ats: str
    ) -> None:
        form = await GenericATSAdapter().extract_form(
            await _page(fake_ats, "/step/2"), step_index=1
        )
        years = form.fields[1]

        assert years.kind is FieldKind.TEXT
        assert years.input_type == "number"
        assert years.required is True
        assert [rule.kind.value for rule in years.validation_rules] == ["min", "max"]
        assert [rule.value for rule in years.validation_rules] == ["0", "50"]

    async def test_a_select_carries_its_options(self, fake_ats: str) -> None:
        form = await GenericATSAdapter().extract_form(
            await _page(fake_ats, "/step/2"), step_index=1
        )
        employment = form.fields[2]

        assert employment.kind is FieldKind.SELECT
        assert employment.required is True
        # The placeholder option (empty value) is presentation,
        # not a choice.
        assert employment.select_options == ("Full-time", "Part-time", "Contract")
        assert employment.options == ("Full-time", "Part-time", "Contract")
        assert employment.metadata["option_values"] == (
            "",
            "full_time",
            "part_time",
            "contract",
        )

    async def test_a_checkbox_is_a_checkbox(self, fake_ats: str) -> None:
        form = await GenericATSAdapter().extract_form(
            await _page(fake_ats, "/step/2"), step_index=1
        )
        sponsorship = form.fields[3]

        assert sponsorship.kind is FieldKind.CHECKBOX
        assert sponsorship.label == "I require visa sponsorship"
        assert sponsorship.required is False

    async def test_a_textarea_is_a_textarea(self, fake_ats: str) -> None:
        form = await GenericATSAdapter().extract_form(
            await _page(fake_ats, "/step/2"), step_index=1
        )
        note = form.fields[5]

        assert note.kind is FieldKind.TEXTAREA
        assert note.label == "Describe your Python services experience"
        assert note.required is False

    async def test_the_mystery_question_is_unknown_and_escalated(
        self, fake_ats: str
    ) -> None:
        """The fake's deliberately unguessable field: the extractor
        must not guess its kind, and must flag it for review."""
        form = await GenericATSAdapter().extract_form(
            await _page(fake_ats, "/step/2"), step_index=1
        )
        referral = form.fields[4]

        assert referral.kind is FieldKind.UNKNOWN
        assert referral.needs_user_review is True
        assert referral.label == "How did you hear about us?"
        assert form.unresolved() == (referral,)

    async def test_step_two_fields_carry_the_step_number(self, fake_ats: str) -> None:
        form = await GenericATSAdapter().extract_form(
            await _page(fake_ats, "/step/2"), step_index=1
        )

        assert all(field.page_step == 1 for field in form.fields)
        assert all(field.section == "Step 2 of 2: Experience" for field in form.fields)


class TestGenericFilling:
    async def test_it_fills_a_field_through_the_label(self, fake_ats: str) -> None:
        page = await _page(fake_ats, "/")
        page.will_find("get_by_label", "First name")
        form = await GenericATSAdapter().extract_form(page, step_index=0)

        await GenericATSAdapter().fill_field(page, form.fields[0], "Ada")

        assert page.actions == [("fill", "get_by_label('First name')", "Ada")]

    async def test_it_navigates_to_the_next_step(self, fake_ats: str) -> None:
        page = await _page(fake_ats, "/")
        page.will_find("get_by_role", "button:Continue")

        assert await GenericATSAdapter().navigate_next(page) is True
        assert page.actions == [
            ("click", "get_by_role('button', name='Continue')", None)
        ]
