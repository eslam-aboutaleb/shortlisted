"""The form extraction model (spec §25).

Every attribute the spec requires round-trips through the value
objects: a field extracted from any ATS carries its name, label,
placeholder, aria-label, input type, options per control kind,
required status, validation rules, current value, section and step
number. The answer engine and the human review UI read exactly these
attributes, so a missing one is a field the candidate cannot answer
correctly - or a field the system guesses, which is worse.
"""

from __future__ import annotations

from app.domain.ats.form import (
    UNKNOWN_THRESHOLD,
    FieldResolution,
    ResolutionStrategy,
)
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    FieldKind,
    ValidationRule,
    ValidationRuleKind,
)


def _a_field(**overrides: object) -> ApplicationField:
    """A fully-populated field: every spec §25 attribute, explicitly."""
    attributes: dict[str, object] = {
        "field_id": "first_name",
        "name": "first_name",
        "label": "First name",
        "placeholder": "Ada",
        "aria_label": "First name",
        "input_type": "text",
        "kind": FieldKind.TEXT,
        "required": True,
        "select_options": ("Full-time", "Part-time"),
        "radio_options": ("Yes", "No"),
        "checkbox_options": ("Visa sponsorship",),
        "validation_rules": (
            ValidationRule(kind=ValidationRuleKind.MIN_LENGTH, value="2"),
            ValidationRule(kind=ValidationRuleKind.MAX_LENGTH, value="64"),
        ),
        "current_value": "Ada",
        "section": "Your details",
        "page_step": 1,
        "confidence": 1.0,
        "selector": "#first_name",
    }
    attributes.update(overrides)
    return ApplicationField(**attributes)  # type: ignore[arg-type]


class TestApplicationFieldCarriesEverySpec25Attribute:
    def test_name(self) -> None:
        assert _a_field().name == "first_name"

    def test_label(self) -> None:
        assert _a_field().label == "First name"

    def test_placeholder(self) -> None:
        assert _a_field().placeholder == "Ada"

    def test_aria_label(self) -> None:
        assert _a_field().aria_label == "First name"

    def test_input_type(self) -> None:
        assert _a_field().input_type == "text"

    def test_select_options(self) -> None:
        assert _a_field().select_options == ("Full-time", "Part-time")

    def test_radio_options(self) -> None:
        assert _a_field().radio_options == ("Yes", "No")

    def test_checkbox_options(self) -> None:
        assert _a_field().checkbox_options == ("Visa sponsorship",)

    def test_required_status(self) -> None:
        assert _a_field().required is True

    def test_validation_rules(self) -> None:
        rules = _a_field().validation_rules
        assert len(rules) == 2
        assert rules[0].kind is ValidationRuleKind.MIN_LENGTH
        assert rules[0].value == "2"
        assert rules[1].kind is ValidationRuleKind.MAX_LENGTH

    def test_current_value(self) -> None:
        assert _a_field().current_value == "Ada"

    def test_section(self) -> None:
        assert _a_field().section == "Your details"

    def test_step_number(self) -> None:
        assert _a_field().page_step == 1

    def test_every_attribute_defaults_to_empty(self) -> None:
        """A minimal field is constructible: extraction always succeeds."""
        field = ApplicationField(
            field_id="f", label="F", kind=FieldKind.TEXT, required=False
        )
        assert field.name is None
        assert field.placeholder is None
        assert field.aria_label is None
        assert field.input_type is None
        assert field.select_options == ()
        assert field.radio_options == ()
        assert field.checkbox_options == ()
        assert field.validation_rules == ()
        assert field.current_value is None
        assert field.section is None
        assert field.page_step == 0


class TestReviewRouting:
    def test_an_unknown_kind_needs_user_review(self) -> None:
        field = _a_field(kind=FieldKind.UNKNOWN, confidence=1.0)
        assert field.needs_user_review is True
        assert not field.is_resolved

    def test_low_confidence_needs_user_review(self) -> None:
        field = _a_field(confidence=UNKNOWN_THRESHOLD - 0.1)
        assert field.needs_user_review is True

    def test_a_confident_known_field_does_not_need_review(self) -> None:
        field = _a_field()
        assert field.needs_user_review is False
        assert field.is_resolved

    def test_unresolved_lists_only_unknown_fields(self) -> None:
        form = ApplicationForm(
            fields=(
                _a_field(field_id="known", kind=FieldKind.TEXT),
                _a_field(field_id="mystery", kind=FieldKind.UNKNOWN),
            ),
        )
        assert [f.field_id for f in form.unresolved()] == ["mystery"]


class TestApplicationForm:
    def test_the_form_carries_step_and_navigation_metadata(self) -> None:
        form = ApplicationForm(
            step_index=2,
            fields=(_a_field(),),
            submit_label="Submit application",
            next_label="Continue",
            has_file_input=True,
            is_final_step=True,
        )
        assert form.step_index == 2
        assert form.submit_label == "Submit application"
        assert form.next_label == "Continue"
        assert form.has_file_input is True
        assert form.is_final_step is True

    def test_the_application_id_is_optional_until_the_engine_binds_it(self) -> None:
        """Adapters are stateless: the engine stamps the id after extraction."""
        form = ApplicationForm(step_index=0, fields=())
        assert form.application_id is None


class TestFieldResolution:
    def test_a_resolution_records_the_strategy_and_every_attempt(self) -> None:
        resolution = FieldResolution(
            field_id="first_name",
            resolved=True,
            strategy=ResolutionStrategy.LABEL,
            selector="get_by_label('First name')",
            confidence=1.0,
            attempts=(ResolutionStrategy.LABEL,),
        )
        assert resolution.resolved is True
        assert resolution.strategy is ResolutionStrategy.LABEL
        assert resolution.attempts == (ResolutionStrategy.LABEL,)

    def test_an_unresolved_resolution_carries_all_attempts(self) -> None:
        resolution = FieldResolution(
            field_id="mystery",
            resolved=False,
            attempts=tuple(ResolutionStrategy),
        )
        assert resolution.resolved is False
        assert resolution.strategy is None
        assert resolution.selector is None
        assert len(resolution.attempts) == len(set(ResolutionStrategy))
