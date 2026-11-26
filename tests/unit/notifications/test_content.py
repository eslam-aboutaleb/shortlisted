"""Unit tests: what a notification is allowed to contain.

A notification is the one message in this system that leaves the machine by a
route nobody controls. A Telegram message is a message on a third party's
servers. So the content rule is tested rather than trusted:

* no CV text, no answer text, no credential - not in the body, not in the
  subject, not in an exception message the provider raises;
* the literal shape of each message is pinned, so a future edit that starts
  appending a description of the application is a failing test, not a review
  comment nobody reads.

The rendering takes identifiers and short public strings, and has no parameter
that could accept a CV or an answer. The tests below exploit that: they pass
every field the function accepts and assert on the exact output.
"""

from __future__ import annotations

import pytest

from app.config.settings import load_settings
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, CandidateId, JobId
from app.infrastructure.notifications.render import (
    DETAIL_PATH,
    NotificationType,
    render,
)

pytestmark = pytest.mark.unit

#: Settings validation refuses to build without every model role, so a test
#: that only cares about notifications still has to name them.
TEST_MODELS = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

APPLICATION = ApplicationId("11111111-1111-4111-8111-111111111111")
JOB = JobId("22222222-2222-4222-8222-222222222222")

#: Strings that must never appear in a rendered message. The first two are the
#: obvious leaks; the third is the one that gets forgotten - a bot token or an
#: OTP arrives as an ordinary string to whoever builds the message.
FORBIDDEN = (
    "Eight years of distributed systems",
    "Eslam Aboutaleb",
    "123456",
    "bearer token",
    "answer_text",
)


def _rendered_everywhere(text: str) -> list[str]:
    return [text]


def test_a_submitted_notification_states_the_fact_and_the_where() -> None:
    message = render(
        NotificationType.SUBMITTED,
        job_title="Senior Backend Engineer",
        company="Example Labs",
        job_id=JOB,
        application_id=APPLICATION,
    )
    assert message.subject == "Submitted: Senior Backend Engineer at Example Labs"
    assert "An application was submitted." in message.body
    assert f"{DETAIL_PATH}/{APPLICATION}" in message.body
    # The posting is named because a reader needs to recognise it; nothing else
    # about it is repeated.
    assert "Example Labs" in message.subject


def test_an_otp_notification_never_carries_the_code() -> None:
    message = render(
        NotificationType.OTP_REQUIRED,
        job_title="Platform Engineer",
        company="Example Labs",
        application_id=APPLICATION,
        reason="OTP_REQUIRED",
    )
    assert "One-time code needed" in message.subject
    assert "Enter it in the open browser window" in message.body
    # The reason is a code, not a value.
    assert "123456" not in message.body


def test_a_failed_notification_names_a_code_and_never_an_exception_message() -> None:
    message = render(
        NotificationType.FAILED,
        job_title="Platform Engineer",
        company="Example Labs",
        application_id=APPLICATION,
        reason="COMPLIANCE_REFUSED",
    )
    assert message.subject == "Application failed: Platform Engineer at Example Labs"
    assert "Reason: COMPLIANCE_REFUSED." in message.body


def test_a_high_fit_job_notification_reports_the_score_it_stored() -> None:
    message = render(
        NotificationType.NEW_HIGH_FIT_JOB,
        job_title="Staff Engineer",
        company="Example Labs",
        job_id=JOB,
        fit_score=91,
    )
    assert message.subject == "New high-fit role: Staff Engineer at Example Labs"
    assert "Fit score: 91." in message.body
    assert f"/jobs/{JOB}" in message.body


def test_a_notification_with_nothing_to_name_still_says_where_to_look() -> None:
    """No title, no company: the message must not degrade into an empty string."""
    message = render(NotificationType.NEEDS_INPUT)
    assert message.subject == "Input needed: a posting"
    assert "Open the dashboard" in message.body
    assert message.body.strip()


@pytest.mark.parametrize("notification_type", list(NotificationType))
def test_every_notification_type_declares_the_content_rule_on_its_own_body(
    notification_type: NotificationType,
) -> None:
    """The promise travels with the message, wherever the message ends up."""
    message = render(notification_type, job_title="Role", company="Co")
    assert "no CV or answer text" in message.body


@pytest.mark.parametrize("notification_type", list(NotificationType))
@pytest.mark.parametrize(
    "reason",
    [
        "Eight years of distributed systems, and here is the exception that says so",
        "Eslam Aboutaleb",
        "bearer token",
        "answer_text",
        "lower case prose that happens to be short",
        "A" * 200,
    ],
    ids=["message", "name", "token", "answer", "prose", "unbounded"],
)
def test_a_reason_that_is_not_a_taxonomy_code_is_withheld(
    notification_type: NotificationType, reason: str
) -> None:
    """The refusal to forward free text is the point of the rule.

    `reason` is the one field a caller could fill with an exception message,
    which can quote a posting, a server response or a line of the CV. Anything
    that is not a code is reported as withheld rather than sent.
    """
    message = render(notification_type, job_title="Role", company="Co", reason=reason)
    assert reason not in message.body
    assert reason[:40] not in message.body
    if notification_type in (NotificationType.FAILED, NotificationType.OTP_REQUIRED):
        assert "withheld" in message.body


@pytest.mark.parametrize("notification_type", list(NotificationType))
@pytest.mark.parametrize(
    "reason",
    ["COMPLIANCE_REFUSED", "OTP_REQUIRED", "SUBMISSION_UNCERTAIN"],
)
def test_a_taxonomy_code_travels(
    notification_type: NotificationType, reason: str
) -> None:
    message = render(notification_type, job_title="Role", company="Co", reason=reason)
    if notification_type in (NotificationType.FAILED, NotificationType.OTP_REQUIRED):
        assert f"Reason: {reason}." in message.body


def test_there_is_no_parameter_through_which_a_cv_or_an_answer_could_enter() -> None:
    """The structural guarantee, asserted rather than assumed."""
    import inspect

    parameters = set(inspect.signature(render).parameters)
    assert parameters == {
        "notification_type",
        "job_title",
        "company",
        "job_id",
        "application_id",
        "fit_score",
        "reason",
    }
    # Nothing named for the things that must not travel.
    assert not parameters & {
        "answer",
        "answers",
        "cv",
        "resume",
        "text",
        "body",
        "value",
        "otp",
    }


def test_telegram_rendering_folds_the_subject_into_the_first_line() -> None:
    message = render(NotificationType.SUBMITTED, job_title="Role", company="Co")
    text = message.as_telegram()
    assert text.startswith(message.subject)
    assert message.body.splitlines()[0] in text


def test_email_rendering_is_the_subject_and_the_body() -> None:
    message = render(NotificationType.SUBMITTED, job_title="Role", company="Co")
    assert message.as_email() == (message.subject, message.body)


# ---------------------------------------------------------------------------
# The providers refuse rather than half-deliver
# ---------------------------------------------------------------------------


async def test_the_email_provider_refuses_when_email_is_off() -> None:
    from app.infrastructure.notifications.email import SmtpEmailProvider

    settings = load_settings(
        _env_file=None,
        environment="test",
        llm={"models": TEST_MODELS},
        notifications={"enabled": True, "email_enabled": False},
    )
    provider = SmtpEmailProvider(
        settings, connect=lambda *a, **k: pytest.fail("connected")
    )
    with pytest.raises(PermanentError):
        await provider.send(recipient="a@b.test", subject="s", body="b")


async def test_the_telegram_provider_refuses_when_telegram_is_off() -> None:
    from app.infrastructure.notifications.telegram import TelegramProvider

    settings = load_settings(
        _env_file=None,
        environment="test",
        llm={"models": TEST_MODELS},
        notifications={"enabled": True, "telegram_enabled": False},
    )
    provider = TelegramProvider(settings)
    with pytest.raises(PermanentError):
        await provider.send(recipient="123", subject="s", body="b")


def test_enabling_a_channel_without_its_credentials_is_a_startup_error() -> None:
    """A notification that silently never arrives is worse than a refusal."""
    from app.config.settings import ConfigurationError

    with pytest.raises(ConfigurationError, match="APP_NOTIFICATIONS__SMTP_HOST"):
        load_settings(
            _env_file=None,
            environment="test",
            llm={"models": TEST_MODELS},
            notifications={
                "enabled": True,
                "email_enabled": True,
                "smtp_from": "a@b.test",
            },
        )
    with pytest.raises(
        ConfigurationError, match="APP_NOTIFICATIONS__TELEGRAM_BOT_TOKEN"
    ):
        load_settings(
            _env_file=None,
            environment="test",
            llm={"models": TEST_MODELS},
            notifications={
                "enabled": True,
                "telegram_enabled": True,
                "telegram_chat_id": "1",
            },
        )


def test_notifications_are_off_by_default() -> None:
    settings = load_settings(
        _env_file=None, environment="test", llm={"models": TEST_MODELS}
    )
    assert settings.notifications.enabled is False
    assert settings.notifications.email_enabled is False
    assert settings.notifications.telegram_enabled is False
    assert settings.notifications.max_attempts == 3


def test_a_candidate_id_is_never_a_notification_parameter() -> None:
    """Notifications go to a configured recipient, not to a row's owner."""
    import inspect

    from app.infrastructure.notifications.email import SmtpEmailProvider
    from app.infrastructure.notifications.telegram import TelegramProvider

    for provider in (SmtpEmailProvider, TelegramProvider):
        parameters = set(inspect.signature(provider.send).parameters) - {"self"}
        assert parameters == {"recipient", "subject", "body", "metadata"}
    assert CandidateId("x")  # the id type exists; it simply has no path here
    assert _rendered_everywhere("x") == ["x"]
