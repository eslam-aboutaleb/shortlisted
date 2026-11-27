"""The Workable adapter, against the real Gramian apply form.

`tests/fixtures/workable_apply_form.html` is the `<form>` of
`apply.workable.com/gramian/j/3630C28B2A/apply/` as a headless browser
rendered it, with SVGs, classes and the geo-IP address value removed. It
is the only place the adapter's claims are tested against Workable's own
markup. It proves extraction. It does not prove that filling or
submitting works on the live site: no test here drives a browser.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.infrastructure.ats.conftest import FakePage

from app.domain.ports import FieldKind
from app.infrastructure.ats.base import BaseATSAdapter
from app.infrastructure.ats.workable import WorkableAdapter

pytestmark = pytest.mark.unit

FORM = (Path(__file__).parents[3] / "fixtures" / "workable_apply_form.html").read_text()


class TestWorkableCanHandle:
    def test_matches_workable_hosts(self) -> None:
        adapter = WorkableAdapter()
        assert adapter.can_handle("https://apply.workable.com/gramian/j/3630C28B2A/apply/")
        assert adapter.can_handle("https://apply.workable.com/j/3630C28B2A")

    def test_rejects_other_platforms(self) -> None:
        adapter = WorkableAdapter()
        assert not adapter.can_handle("https://boards.greenhouse.io/jobs/1")
        assert not adapter.can_handle("https://acme.ashbyhq.com/apply/1")
        assert not adapter.can_handle("https://example.com/apply")


class TestWorkableExtractionOnTheRealForm:
    async def _form(self):
        return await WorkableAdapter().extract_form(FakePage(FORM), step_index=0)

    async def test_the_standard_fields_are_found_by_their_stable_names(self) -> None:
        form = await self._form()
        by_id = {field.field_id: field for field in form.fields}

        assert by_id["firstname"].label == "*First name"
        assert by_id["firstname"].required is True
        assert by_id["email"].kind is FieldKind.EMAIL
        assert by_id["summary"].kind is FieldKind.TEXTAREA
        assert by_id["summary"].required is False
        assert by_id["gdpr"].kind is FieldKind.CHECKBOX
        assert form.is_final_step is True

    async def test_the_phone_control_is_labelled_through_aria_labelledby(self) -> None:
        by_id = {field.field_id: field for field in (await self._form()).fields}

        assert by_id["input_phone"].kind is FieldKind.PHONE
        assert by_id["input_phone"].label == "Phone"

    async def test_the_resume_is_a_required_file_field(self) -> None:
        files = [f for f in (await self._form()).fields if f.kind is FieldKind.FILE]

        assert len(files) == 1
        assert files[0].required is True

    async def test_a_choice_question_carries_its_question_and_clean_options(self) -> None:
        """The question lives in the radiogroup's `aria-labelledby`, and the
        option labels carry an icon fallback text that is not part of them."""
        by_id = {field.field_id: field for field in (await self._form()).fields}

        degree = by_id["QA_12699244"]
        assert degree.kind is FieldKind.RADIO
        assert degree.label.startswith("What is your highest completed academic qualification")
        assert degree.options == (
            "Master's degree",
            "PhD",
            "Other doctoral or equivalent research qualification",
        )
        assert by_id["QA_12699247"].options == ("YES", "NO")
        assert by_id["QA_12699247"].label.startswith("Can you commit approximately 15 hours")
        assert all("SVG" not in option for f in by_id.values() for option in f.options)

    async def test_every_required_question_is_visible_to_the_caller(self) -> None:
        """Nothing required may be hidden, or an agent would submit without it."""
        required = {f.field_id for f in (await self._form()).fields if f.required}

        assert {
            "firstname",
            "lastname",
            "email",
            "QA_12699243",
            "QA_12699244",
            "QA_12699245",
            "QA_12699246",
            "QA_12699247",
            "QA_12699248",
        } <= required


class TestWorkableSelectorStrategy:
    def test_the_name_strategy_is_probed_before_placeholder(self) -> None:
        from app.domain.ats.form import ResolutionStrategy

        chain = WorkableAdapter.SELECTOR_CHAIN
        assert chain.index(ResolutionStrategy.NAME) < chain.index(ResolutionStrategy.PLACEHOLDER)

    def test_it_inherits_extraction_and_fill_from_the_base(self) -> None:
        assert issubclass(WorkableAdapter, BaseATSAdapter)
        assert "fill" in WorkableAdapter.capabilities
        assert "submit" not in WorkableAdapter.capabilities


class TestBaseLabelling:
    """The base-extractor changes the Workable form needed, tested on their own."""

    async def test_svg_text_is_not_part_of_a_label(self) -> None:
        html = (
            '<form><label for="a">Name<svg><desc>SVGs not supported</desc></svg></label>'
            '<input id="a" name="a" type="text"></form>'
        )
        form = await WorkableAdapter().extract_form(FakePage(html), step_index=0)

        assert form.fields[0].label == "Name"

    async def test_a_fieldset_named_by_aria_labelledby_labels_its_radios(self) -> None:
        html = (
            '<form><span id="q">Remote ok?</span>'
            '<fieldset aria-labelledby="q">'
            '<label><input type="radio" name="r" value="1">Yes</label>'
            '<label><input type="radio" name="r" value="2">No</label>'
            "</fieldset></form>"
        )
        form = await WorkableAdapter().extract_form(FakePage(html), step_index=0)

        assert form.fields[0].label == "Remote ok?"
        assert form.fields[0].options == ("Yes", "No")

    async def test_a_legend_still_wins_over_aria_labelledby(self) -> None:
        html = (
            '<form><span id="q">Other</span>'
            '<fieldset aria-labelledby="q"><legend>Legend</legend>'
            '<label><input type="radio" name="r" value="1">Yes</label>'
            '<label><input type="radio" name="r" value="2">No</label>'
            "</fieldset></form>"
        )
        form = await WorkableAdapter().extract_form(FakePage(html), step_index=0)

        assert form.fields[0].label == "Legend"
