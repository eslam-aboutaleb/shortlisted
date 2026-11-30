"""The base adapter: selector strategy and shared behaviour (spec §94).

The selector strategy is the adversarial core: label-first resolution
(`get_by_label` before any CSS or XPath), the fallback chain in the
spec §94 order, every fallback step logged, and a guard that rejects
deep CSS selectors and absolute XPath before they reach a page. Each
rule has its own test because a selector that silently stops matching
is worse than an error: it fills the wrong control, or none.
"""

from __future__ import annotations

from typing import Any, ClassVar

import pytest
import structlog
from tests.unit.infrastructure.ats.conftest import FORM_HTML, FakePage

from app.domain.ats.form import ResolutionStrategy
from app.domain.common.errors import PermanentError
from app.domain.ports import (
    ApplicationField,
    FieldKind,
    InterruptReason,
)
from app.infrastructure.ats.base import (
    MAX_SELECTOR_DEPTH,
    BaseATSAdapter,
    captcha_kind,
    extract_form_from_html,
    guard_selector,
)


def _field(**overrides: Any) -> ApplicationField:
    """A field with every resolution attribute populated."""
    attributes: dict[str, Any] = {
        "field_id": "first_name",
        "name": "first_name",
        "label": "First name",
        "placeholder": "Ada",
        "kind": FieldKind.TEXT,
        "required": True,
    }
    attributes.update(overrides)
    return ApplicationField(**attributes)


# ---------------------------------------------------------------------------
# Label-first resolution
# ---------------------------------------------------------------------------


async def test_a_label_hit_resolves_without_any_fallback() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("get_by_label", "First name")
    adapter = BaseATSAdapter()

    resolution = await adapter.resolve_field(page, _field())

    assert resolution.resolved is True
    assert resolution.strategy is ResolutionStrategy.LABEL
    assert resolution.selector == "get_by_label('First name')"
    # Label-first: nothing else was probed, and no CSS/XPath was built.
    assert page.attempts == [("get_by_label", "First name")]


async def test_a_partial_label_hit_is_the_third_step_not_the_first() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("get_by_label", "~First name")
    adapter = BaseATSAdapter()

    resolution = await adapter.resolve_field(page, _field())

    assert resolution.strategy is ResolutionStrategy.LABEL_PARTIAL
    assert [a[0] for a in page.attempts] == [
        "get_by_label",
        "get_by_role",
        "get_by_label",
    ]


# ---------------------------------------------------------------------------
# The fallback chain (spec §94 order)
# ---------------------------------------------------------------------------


async def test_the_fallback_chain_runs_in_spec_94_order() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("locator", '[name="first_name"]')
    adapter = BaseATSAdapter()

    resolution = await adapter.resolve_field(page, _field())

    assert resolution.resolved is True
    assert resolution.strategy is ResolutionStrategy.NAME
    assert page.attempts == [
        ("get_by_label", "First name"),
        ("get_by_role", "textbox"),
        ("get_by_label", "~First name"),
        ("get_by_placeholder", "Ada"),
        ("locator", '[name="first_name"]'),
    ]


async def test_a_stable_id_is_used_when_every_attribute_misses() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("locator", "#first_name")
    adapter = BaseATSAdapter()

    resolution = await adapter.resolve_field(page, _field())

    assert resolution.strategy is ResolutionStrategy.ID
    assert resolution.selector == "#first_name"


async def test_a_data_test_id_is_used_when_the_id_misses() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("get_by_test_id", "first_name")
    adapter = BaseATSAdapter()

    resolution = await adapter.resolve_field(page, _field())

    assert resolution.strategy is ResolutionStrategy.TEST_ID


async def test_generated_ids_are_never_used_as_selectors() -> None:
    """Workday-style request-time ids would break on the next load."""
    page = FakePage(FORM_HTML)
    page.will_find("get_by_test_id", "wdf0a1b2c3")
    adapter = BaseATSAdapter()
    field = _field(field_id="wdf0a1b2c3", name="firstName", label="First name")

    resolution = await adapter.resolve_field(page, field)

    assert ResolutionStrategy.ID not in resolution.attempts
    assert resolution.strategy is ResolutionStrategy.TEST_ID


async def test_a_platform_selector_is_the_guarded_last_resort() -> None:
    class _PlatformAdapter(BaseATSAdapter):
        name = "platform"
        FIELD_SELECTORS: ClassVar[dict[str, str]] = {"first_name": "#application_first_name"}

    page = FakePage(FORM_HTML)
    page.will_find("locator", "#application_first_name")

    resolution = await _PlatformAdapter().resolve_field(page, _field())

    assert resolution.resolved is True
    assert resolution.strategy is ResolutionStrategy.PLATFORM
    assert resolution.selector == "#application_first_name"


async def test_the_extraction_selector_hint_is_tried_after_the_platform_map() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("locator", ".custom-widget input")
    adapter = BaseATSAdapter()

    resolution = await adapter.resolve_field(page, _field(selector=".custom-widget input"))

    assert resolution.strategy is ResolutionStrategy.CSS


async def test_an_unresolved_field_reports_every_attempt() -> None:
    page = FakePage(FORM_HTML)
    adapter = BaseATSAdapter()

    resolution = await adapter.resolve_field(page, _field())

    assert resolution.resolved is False
    assert resolution.strategy is None
    assert resolution.selector is None
    assert len(resolution.attempts) == 7  # the whole chain, nothing skipped


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


async def test_every_fallback_step_is_logged() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("locator", '[name="first_name"]')
    adapter = BaseATSAdapter()

    with structlog.testing.capture_logs() as logs:
        await adapter.resolve_field(page, _field())

    fallbacks = [entry for entry in logs if entry.get("event") == "ats.selector.fallback"]
    assert [entry["strategy"] for entry in fallbacks] == [
        "label",
        "aria_role",
        "label_partial",
        "placeholder",
    ]
    resolved = [entry for entry in logs if entry.get("event") == "ats.selector.resolved"]
    assert len(resolved) == 1
    assert resolved[0]["strategy"] == "name"
    assert resolved[0]["field_id"] == "first_name"


async def test_an_unresolved_field_is_logged_with_its_attempts() -> None:
    page = FakePage(FORM_HTML)
    adapter = BaseATSAdapter()

    with structlog.testing.capture_logs() as logs:
        await adapter.resolve_field(page, _field())

    unresolved = [entry for entry in logs if entry.get("event") == "ats.selector.unresolved"]
    assert len(unresolved) == 1
    assert unresolved[0]["attempts"] == [
        "label",
        "aria_role",
        "label_partial",
        "placeholder",
        "name",
        "id",
        "test_id",
    ]


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------


def test_deep_css_selectors_are_rejected() -> None:
    deep = "html body main form fieldset div input"
    with pytest.raises(PermanentError) as excinfo:
        guard_selector(deep)
    assert excinfo.value.details["depth"] > MAX_SELECTOR_DEPTH


def test_absolute_xpath_is_rejected() -> None:
    with pytest.raises(PermanentError):
        guard_selector("/html/body/div/input")


def test_an_xpath_function_call_is_rejected() -> None:
    with pytest.raises(PermanentError):
        guard_selector("(//div[@id='x'])[1]")


def test_reasonable_selectors_pass_the_guard() -> None:
    for selector in (
        "#first_name",
        "form#application > input",
        "[data-automation-id='firstName']",
        ".custom-widget input",
    ):
        assert guard_selector(selector) == selector


async def test_a_deep_platform_selector_is_rejected_before_it_reaches_the_page() -> None:
    class _BadAdapter(BaseATSAdapter):
        name = "bad"
        FIELD_SELECTORS: ClassVar[dict[str, str]] = {
            "first_name": "html body main form fieldset div input"
        }

    page = FakePage(FORM_HTML)
    with pytest.raises(PermanentError):
        await _BadAdapter().resolve_field(page, _field())
    assert page.actions == []


# ---------------------------------------------------------------------------
# Filling
# ---------------------------------------------------------------------------


async def test_a_text_field_is_filled_through_the_resolved_locator() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("get_by_label", "First name")
    adapter = BaseATSAdapter()

    await adapter.fill_field(page, _field(), "Ada")

    assert page.actions == [("fill", "get_by_label('First name')", "Ada")]


async def test_a_select_field_is_filled_by_option_value() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("get_by_label", "Employment type")
    adapter = BaseATSAdapter()

    await adapter.fill_field(
        page, _field(label="Employment type", kind=FieldKind.SELECT), "full_time"
    )

    assert page.actions == [("select_option", "get_by_label('Employment type')", "full_time")]


async def test_a_checkbox_is_checked_or_unchecked_by_the_answer() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("get_by_label", "Sponsorship")
    adapter = BaseATSAdapter()
    field = _field(label="Sponsorship", kind=FieldKind.CHECKBOX)

    await adapter.fill_field(page, field, "yes")
    await adapter.fill_field(page, field, "no")

    assert [action[0] for action in page.actions] == ["check", "uncheck"]


RADIO_GROUP = 'input[type="radio"][name="contact_method"]'


async def test_a_radio_group_is_filled_by_option_label() -> None:
    """A radio group is one field: the answer names an option, and the
    option's own control inside the named group is what gets checked."""
    page = FakePage(FORM_HTML)
    page.will_radio(RADIO_GROUP, [("Email", "email"), ("Phone", "phone")])
    adapter = BaseATSAdapter()
    field = _field(name="contact_method", kind=FieldKind.RADIO, radio_options=("Email", "Phone"))

    await adapter.fill_field(page, field, "Phone")

    assert page.actions == [("check", f"{RADIO_GROUP}.nth(1)", None)]


async def test_a_radio_option_label_that_also_names_a_text_field_stays_in_its_group() -> None:
    """An option label like "Email" can label a text field on the same
    form; the group scope is what keeps the check off the wrong control."""
    page = FakePage(FORM_HTML)
    page.will_radio(RADIO_GROUP, [("Email", "email"), ("Phone", "phone")])
    adapter = BaseATSAdapter()
    field = _field(name="contact_method", kind=FieldKind.RADIO, radio_options=("Email", "Phone"))

    await adapter.fill_field(page, field, "Email")

    assert page.actions == [("check", f"{RADIO_GROUP}.nth(0)", None)]


async def test_a_radio_answer_matching_two_options_is_refused() -> None:
    """Two options the answer cannot tell apart is an error, never a
    guess: checking the wrong radio sends the wrong answer."""
    page = FakePage(FORM_HTML)
    page.will_radio(RADIO_GROUP, [("Yes", "yes_a"), ("Yes", "yes_b")])
    adapter = BaseATSAdapter()
    field = _field(name="contact_method", kind=FieldKind.RADIO, radio_options=("Yes", "Yes"))

    with pytest.raises(PermanentError):
        await adapter.fill_field(page, field, "Yes")

    assert page.actions == []


async def test_an_unnamed_radio_group_falls_back_to_a_role_lookup() -> None:
    """A group the extractor could not name resolves the option by its
    role, so a like-labelled text field still cannot be checked."""
    page = FakePage(FORM_HTML)
    page.will_find("get_by_role", "radio:Phone")
    adapter = BaseATSAdapter()
    field = _field(name=None, kind=FieldKind.RADIO, radio_options=("Email", "Phone"))

    await adapter.fill_field(page, field, "Phone")

    assert page.actions == [("check", "get_by_role('radio', name='Phone')", None)]


async def test_a_radio_answer_that_is_not_an_option_is_an_error() -> None:
    page = FakePage(FORM_HTML)
    page.will_radio(RADIO_GROUP, [("Email", "email"), ("Phone", "phone")])
    adapter = BaseATSAdapter()
    field = _field(name="contact_method", kind=FieldKind.RADIO, radio_options=("Email", "Phone"))

    with pytest.raises(PermanentError):
        await adapter.fill_field(page, field, "Fax")

    assert page.actions == []


async def test_a_file_field_is_never_filled_through_the_adapter() -> None:
    """The engine attaches a stored resume via the BrowserSession port."""
    page = FakePage(FORM_HTML)
    adapter = BaseATSAdapter()

    with pytest.raises(PermanentError):
        await adapter.fill_field(page, _field(kind=FieldKind.FILE), "resume.pdf")

    assert page.actions == []


async def test_an_unknown_field_is_never_guessed() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("get_by_label", "Mystery")
    adapter = BaseATSAdapter()

    with pytest.raises(PermanentError):
        await adapter.fill_field(page, _field(label="Mystery", kind=FieldKind.UNKNOWN), "x")

    assert page.actions == []


async def test_filling_an_unresolved_field_is_an_error() -> None:
    page = FakePage(FORM_HTML)
    adapter = BaseATSAdapter()

    with pytest.raises(PermanentError):
        await adapter.fill_field(page, _field(), "Ada")

    assert page.actions == []


# ---------------------------------------------------------------------------
# URL handling and page detection
# ---------------------------------------------------------------------------


def test_can_handle_matches_the_host_and_its_subdomains() -> None:
    adapter = BaseATSAdapter()
    adapter.host_patterns = ("example.com",)

    assert adapter.can_handle("https://example.com/apply")
    assert adapter.can_handle("https://boards.example.com/jobs/1")
    assert not adapter.can_handle("https://other.com/apply")
    assert not adapter.can_handle("https://notexample.com/apply")


async def test_detect_application_requires_a_form_control() -> None:
    adapter = BaseATSAdapter()

    assert await adapter.detect_application(FakePage(FORM_HTML)) is True
    empty = FakePage("<html><body><p>No form here.</p></body></html>")
    assert await adapter.detect_application(empty) is False


async def test_a_password_input_is_a_login_interrupt() -> None:
    html = '<html><body><form><input id="pw" type="password"></form></body></html>'
    assert await BaseATSAdapter().detect_auth_requirement(FakePage(html)) is (
        InterruptReason.LOGIN_REQUIRED
    )


async def test_a_one_time_code_input_is_an_otp_interrupt() -> None:
    html = '<html><body><form><input id="otp" autocomplete="one-time-code"></form></body></html>'
    assert await BaseATSAdapter().detect_auth_requirement(FakePage(html)) is (
        InterruptReason.OTP_REQUIRED
    )


async def test_a_numeric_input_labelled_as_a_code_is_an_otp_interrupt() -> None:
    html = (
        '<html><body><form><label for="c">Verification code</label>'
        '<input id="c" inputmode="numeric"></form></body></html>'
    )
    assert await BaseATSAdapter().detect_auth_requirement(FakePage(html)) is (
        InterruptReason.OTP_REQUIRED
    )


async def test_a_plain_form_has_no_auth_requirement() -> None:
    assert await BaseATSAdapter().detect_auth_requirement(FakePage(FORM_HTML)) is None


async def test_a_recaptcha_iframe_is_a_captcha() -> None:
    html = (
        '<html><body><iframe src="https://www.google.com/recaptcha/api2/anchor">'
        "</iframe></body></html>"
    )
    assert await BaseATSAdapter().detect_captcha(FakePage(html)) is True


async def test_a_plain_form_is_not_a_captcha() -> None:
    assert await BaseATSAdapter().detect_captcha(FakePage(FORM_HTML)) is False


async def test_a_confirmation_page_is_detected() -> None:
    html = "<html><body><h1>Application received</h1><p>Thank you.</p></body></html>"
    assert await BaseATSAdapter().detect_submission(FakePage(html)) is True


async def test_a_form_page_is_not_a_confirmation() -> None:
    assert await BaseATSAdapter().detect_submission(FakePage(FORM_HTML)) is False


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------


async def test_navigate_next_clicks_the_next_button() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("get_by_role", "button:Continue")
    adapter = BaseATSAdapter()

    assert await adapter.navigate_next(page) is True
    assert page.actions == [("click", "get_by_role('button', name='Continue')", None)]


async def test_navigate_next_without_a_next_button_is_a_no_op() -> None:
    html = '<html><body><form><button type="submit">Submit</button></form></body></html>'
    page = FakePage(html)

    assert await BaseATSAdapter().navigate_next(page) is False
    assert page.actions == []


async def test_card_fields_are_a_payment_interrupt_not_a_form() -> None:
    html = (
        '<html><body><form><label for="cc">Card number</label>'
        '<input id="cc" autocomplete="cc-number"></form></body></html>'
    )
    assert await BaseATSAdapter().detect_auth_requirement(FakePage(html)) is (
        InterruptReason.PAYMENT_REQUIRED
    )


async def test_a_passport_upload_is_an_id_interrupt_not_a_resume_field() -> None:
    html = (
        '<html><body><form><label for="doc">Upload your passport</label>'
        '<input id="doc" type="file"></form></body></html>'
    )
    assert await BaseATSAdapter().detect_auth_requirement(FakePage(html)) is (
        InterruptReason.ID_UPLOAD_REQUIRED
    )


async def test_a_plain_resume_upload_is_not_an_id_interrupt() -> None:
    html = (
        '<html><body><form><label for="cv">Upload your resume</label>'
        '<input id="cv" type="file"></form></body></html>'
    )
    assert await BaseATSAdapter().detect_auth_requirement(FakePage(html)) is None


async def test_a_verify_your_email_wall_is_an_email_verification_interrupt() -> None:
    html = (
        "<html><body><h1>Check your inbox</h1>"
        "<p>We sent you a link by email to verify your account.</p></body></html>"
    )
    assert await BaseATSAdapter().detect_auth_requirement(FakePage(html)) is (
        InterruptReason.EMAIL_VERIFICATION_REQUIRED
    )


SIGNUP_HTML = (
    "<html><body><form>"
    '<label for="email">Email</label><input id="email" type="email" required>'
    '<label for="pw">Password</label><input id="pw" type="password" required>'
    '<button type="submit">Create account</button>'
    "</form></body></html>"
)


async def test_a_plain_email_signup_form_is_detected() -> None:
    form = await BaseATSAdapter().signup_form(FakePage(SIGNUP_HTML))
    assert form is not None
    assert [field.input_type for field in form.fields] == ["email", "password"]
    assert form.submit_label == "Create account"


async def test_a_signup_with_an_extra_required_field_is_a_wall_not_a_form() -> None:
    html = (
        "<html><body><form>"
        '<label for="email">Email</label><input id="email" type="email" required>'
        '<label for="phone">Phone number</label><input id="phone" type="tel" required>'
        "<button>Create account</button>"
        "</form></body></html>"
    )
    assert await BaseATSAdapter().signup_form(FakePage(html)) is None


async def test_a_page_without_a_signup_form_has_none() -> None:
    assert await BaseATSAdapter().signup_form(FakePage(FORM_HTML)) is None


async def test_signup_fills_email_and_password_and_clicks_the_button() -> None:
    page = FakePage(SIGNUP_HTML)
    page.will_find("get_by_label", "Email")
    page.will_find("get_by_label", "Password")
    page.will_find("get_by_role", "button:Create account")
    created = await BaseATSAdapter().signup(
        page, email="candidate@example.test", password="correct horse"
    )
    assert created is True
    assert page.actions == [
        ("fill", "get_by_label('Email')", "candidate@example.test"),
        ("fill", "get_by_label('Password')", "correct horse"),
        ("click", "get_by_role('button', name='Create account')", None),
    ]


async def test_signup_where_there_is_no_form_touches_nothing() -> None:
    page = FakePage(FORM_HTML)
    created = await BaseATSAdapter().signup(
        page, email="candidate@example.test", password="correct horse"
    )
    assert created is False
    assert page.actions == []


def test_aria_required_controls_are_required() -> None:
    """React-built boards (Greenhouse job-boards) mark mandatory inputs
    with aria-required and no native required attribute."""
    html = (
        '<form><label for="a">Email*</label>'
        '<input id="a" name="email" aria-required="true">'
        '<label for="b">Website</label><input id="b" name="site" aria-required="false">'
        '<label for="c">Phone</label><input id="c" name="phone" required></form>'
    )
    form = extract_form_from_html(html, step_index=0)
    required = {f.name: f.required for f in form.fields}
    assert required == {"email": True, "site": False, "phone": True}


class _LatePaintPage(FakePage):
    """A single-page app: the form only exists once the page has waited."""

    def __init__(self, html: str) -> None:
        super().__init__("<html><body><div id='root'></div></body></html>")
        self._late = html
        self.waits: list[str] = []

    async def wait_for_selector(self, selector: str, *, timeout: int) -> None:  # noqa: ASYNC109
        self.waits.append(f"selector:{timeout}")
        self._html = self._late

    async def wait_for_load_state(self, state: str, *, timeout: int) -> None:  # noqa: ASYNC109
        self.waits.append(f"{state}:{timeout}")


async def test_extraction_waits_for_a_single_page_app_to_paint_its_form() -> None:
    page = _LatePaintPage('<form><label for="a">Name</label><input id="a" name="name"></form>')
    form = await BaseATSAdapter().extract_form(page, step_index=0)
    assert [f.name for f in form.fields] == ["name"]
    assert [w.split(":")[0] for w in page.waits] == ["selector", "networkidle"]


async def test_extraction_reads_a_page_that_never_paints_a_control() -> None:
    page = FakePage("<html><body><p>closed</p></body></html>")
    form = await BaseATSAdapter().extract_form(page, step_index=0)
    assert form.fields == ()


def test_a_legendless_fieldset_takes_its_question_label() -> None:
    html = (
        "<form><fieldset><label for='q'>Are you legally authorized to work?</label>"
        "<input type='radio' id='q-0' name='q'><label for='q-0'>Yes</label>"
        "<input type='radio' id='q-1' name='q'><label for='q-1'>No</label></fieldset></form>"
    )
    form = extract_form_from_html(html, step_index=0)
    (field,) = form.fields
    assert field.label == "Are you legally authorized to work?"
    assert list(field.options) == ["Yes", "No"]


def test_a_lone_checkbox_in_a_legended_fieldset_is_labelled_by_the_question() -> None:
    html = (
        "<form><fieldset><legend>Point of Data Transfer *</legend>"
        "<input type='checkbox' id='c' name='c' required><label for='c'>Confirm</label>"
        "</fieldset></form>"
    )
    (field,) = extract_form_from_html(html, step_index=0).fields
    assert field.label == "Point of Data Transfer *"
    assert field.required is True


def test_a_self_describing_checkbox_keeps_its_own_label() -> None:
    html = (
        "<form><fieldset><legend>Work authorization</legend>"
        "<input type='checkbox' id='a' name='s'><label for='a'>I require visa sponsorship</label>"
        "</fieldset></form>"
    )
    (field,) = extract_form_from_html(html, step_index=0).fields
    assert field.label == "I require visa sponsorship"


def test_a_react_select_focus_shim_is_not_a_question() -> None:
    html = (
        "<form><label for='loc'>Location *</label><input id='loc' name='loc'>"
        "<input aria-hidden='true' tabindex='-1' required value=''></form>"
    )
    form = extract_form_from_html(html, step_index=0)
    assert [f.name for f in form.fields] == ["loc"]


def test_a_required_marker_is_not_part_of_the_label_lookup() -> None:
    page = FakePage("<form></form>")
    adapter = BaseATSAdapter()
    field = ApplicationField(
        field_id="x", label="Expected Salary *", kind=FieldKind.TEXT, required=True
    )
    adapter._probe(page, ResolutionStrategy.LABEL, field)
    assert ("get_by_label", "Expected Salary") in page.attempts


def test_greenhouse_question_ids_are_stable_and_bracketed_ids_use_an_attribute_selector() -> None:
    html = (
        "<form><label for='question_39228437002'>Expected Salary*</label>"
        "<input id='question_39228437002' name='question_39228437002' type='text'>"
        "<fieldset><legend>Transfer</legend>"
        "<input type='checkbox' id='question_1[]_22' name='question_1[]'>"
        "<label for='question_1[]_22'>Confirm</label></fieldset></form>"
    )
    fields = extract_form_from_html(html, step_index=0).fields
    assert [f.selector for f in fields] == [
        "#question_39228437002",
        '[id="question_1[]_22"]',
    ]


def test_an_invisible_recaptcha_badge_is_not_a_challenge() -> None:
    html = (
        '<html><body><div class="grecaptcha-badge"></div><iframe title="reCAPTCHA" '
        'src="https://www.recaptcha.net/recaptcha/enterprise/anchor?k=x&size=invisible">'
        "</iframe><textarea id='g-recaptcha-response'></textarea></body></html>"
    )
    assert captcha_kind(html) == "invisible"


async def test_an_invisible_badge_does_not_stop_the_run_but_a_visible_widget_does() -> None:
    adapter = BaseATSAdapter()
    invisible = '<body><iframe src="https://x/recaptcha/enterprise/anchor?size=invisible"></iframe>'
    visible = '<body><div class="g-recaptcha" data-sitekey="k"></div>'
    hcaptcha = '<body><iframe src="https://newassets.hcaptcha.com/captcha/v1"></iframe>'
    assert await adapter.detect_captcha(FakePage(invisible)) is False
    assert await adapter.detect_captcha(FakePage(visible)) is True
    assert await adapter.detect_captcha(FakePage(hcaptcha)) is True
    assert captcha_kind("<body><form></form></body>") is None


def test_the_captcha_response_field_is_not_a_question() -> None:
    html = (
        "<form><label for='n'>Name</label><input id='n' name='n'>"
        "<textarea id='g-recaptcha-response-100000' name='g-recaptcha-response'></textarea></form>"
    )
    assert [f.name for f in extract_form_from_html(html, step_index=0).fields] == ["n"]


def test_a_question_titled_required_in_its_field_entry_is_required() -> None:
    html = (
        "<form><div class='_fieldEntry_x ashby-field-entry'>"
        "<label class='_heading_1 _required_2' for='q'>Authorized?</label>"
        "<fieldset><input type='radio' name='g' id='a'><label for='a'>Yes</label>"
        "<input type='radio' name='g' id='b'><label for='b'>No</label></fieldset></div>"
        "<div class='_fieldEntry_x'><label class='_heading_1' for='t'>Twitter</label>"
        "<input id='t' name='t'></div></form>"
    )
    fields = {f.name: f for f in extract_form_from_html(html, step_index=0).fields}
    assert fields["g"].required is True
    assert fields["t"].required is False


def test_a_per_load_uuid_prefix_is_not_part_of_a_field_id() -> None:
    uid = "2900b1c8-9b9e-445b-a844-b0a26ad58766"
    html = (
        f"<form><fieldset><label>Authorized?</label>"
        f"<input type='radio' name='{uid}_q1' id='{uid}_q1-0'><label for='{uid}_q1-0'>Yes</label>"
        f"<input type='radio' name='{uid}_q1' id='{uid}_q1-1'><label for='{uid}_q1-1'>No</label>"
        f"</fieldset><input type='checkbox' id='{uid}__consent-0'></form>"
    )
    ids = [f.field_id for f in extract_form_from_html(html, step_index=0).fields]
    assert ids == ["q1", "_consent-0"]


# ---------------------------------------------------------------------------
# Submit, the answered-by-name fill, signup and the confirmation text
# ---------------------------------------------------------------------------


async def test_submit_clicks_the_submit_button_and_reports_none_when_absent() -> None:
    page = FakePage('<html><body><form><button type="submit">Submit application</button></form>')
    page.will_find("get_by_role", "button:Submit application")

    assert await BaseATSAdapter().submit(page) is True
    assert page.actions == [("click", "get_by_role('button', name='Submit application')", None)]

    bare = FakePage("<html><body><form><button>Cancel</button></form></body></html>")
    assert await BaseATSAdapter().submit(bare) is False


async def test_a_submit_button_the_page_cannot_find_is_not_clicked() -> None:
    page = FakePage('<html><body><form><button type="submit">Submit</button></form></body></html>')

    assert await BaseATSAdapter().submit(page) is False
    assert page.actions == []


async def test_an_answer_the_candidate_gave_by_name_is_typed_into_the_resolved_control() -> None:
    page = FakePage(FORM_HTML)
    page.will_find("get_by_label", "First name")

    await BaseATSAdapter().fill_unresolved(page, _field(kind=FieldKind.UNKNOWN), "Ada")

    assert page.actions == [("fill", "get_by_label('First name')", "Ada")]


async def test_an_unknown_control_with_no_selector_is_refused_loudly() -> None:
    page = FakePage(FORM_HTML)

    with pytest.raises(PermanentError):
        await BaseATSAdapter().fill_unresolved(page, _field(kind=FieldKind.UNKNOWN), "Ada")

    assert page.actions == []


_SIGNUP = (
    "<html><body><form>"
    '<label for="e">Email</label><input id="e" type="email">'
    '<label for="p">Password</label><input id="p" type="password">'
    '<input type="hidden" name="csrf"><button type="submit">Create account</button>'
    "</form></body></html>"
)


async def test_a_plain_signup_form_is_recognised_with_its_two_fields_and_button() -> None:
    form = await BaseATSAdapter().signup_form(FakePage(_SIGNUP))

    assert form is not None
    assert [f.input_type for f in form.fields] == ["email", "password"]
    assert form.submit_label == "Create account"


@pytest.mark.parametrize(
    "html",
    [
        "<html><body><p>No form here</p></body></html>",
        '<html><body><form><input type="email"><input type="email"></form></body></html>',
        '<html><body><form><input type="email"><input type="password">'
        '<input type="password"></form></body></html>',
        '<html><body><form><input type="email"><input type="tel" required></form></body></html>',
    ],
)
async def test_a_form_that_is_not_plain_is_not_a_signup(html: str) -> None:
    assert await BaseATSAdapter().signup_form(FakePage(html)) is None


async def test_signup_types_the_credentials_and_clicks_the_button() -> None:
    page = FakePage(_SIGNUP)
    page.will_find("get_by_label", "email")
    page.will_find("get_by_label", "Password")
    page.will_find("get_by_label", "Email")
    page.will_find("get_by_role", "button:Create account")

    assert await BaseATSAdapter().signup(page, email="a@b.c", password="pw") is True

    filled = [(target, value) for action, target, value in page.actions if action == "fill"]
    assert ("get_by_label('Email')", "a@b.c") in filled
    assert ("get_by_label('Password')", "pw") in filled


async def test_signup_without_a_form_does_nothing() -> None:
    page = FakePage("<html><body>nothing</body></html>")

    assert await BaseATSAdapter().signup(page, email="a@b.c", password="pw") is False
    assert page.actions == []


async def test_the_confirmation_text_is_the_heading_or_a_phrase_from_the_body() -> None:
    adapter = BaseATSAdapter()
    heading = FakePage("<html><body><h2>Application received</h2></body></html>")
    inline = FakePage("<html><body><p>Hello. Your application has been submitted. Bye.</p></body>")
    nothing = FakePage("<html><body><p>Fill in the form</p></body></html>")

    assert await adapter.confirmation_text(heading) == "Application received"
    assert "submitted" in await adapter.confirmation_text(inline)
    assert await adapter.confirmation_text(nothing) == ""
    assert await adapter.captcha_challenge(nothing) is None
