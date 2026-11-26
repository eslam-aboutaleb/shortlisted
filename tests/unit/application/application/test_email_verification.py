"""The mailbox reader's trust rules, pinned one per test.

A verification email is an attack surface with a polite subject line,
so each rule exists as its own test: a code from the wrong sender, a
code that is too old, a second plausible code, a link that leaves the
ATS domain - each one must lose, visibly.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.application.application.email_verification import (
    RawMessage,
    extract_codes,
    extract_links,
    select_verification_code,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 5, 4, 8, 0, tzinfo=UTC)
ATS_DOMAIN = "greenhouse.io"


def _message(
    body: str,
    *,
    sender: str = "no-reply@greenhouse.io",
    received_at: datetime = NOW,
) -> RawMessage:
    return RawMessage(
        sender=sender,
        subject="Verify your account",
        body=body,
        received_at=received_at,
    )


def test_a_code_with_code_words_next_to_it_is_a_candidate() -> None:
    assert extract_codes("Your verification code is 482913. Enter it to continue.") == [
        "482913"
    ]


def test_a_bare_digit_run_is_a_number_not_a_code() -> None:
    assert extract_codes("Your application 482913 was received.") == []


def test_the_wrong_sender_is_not_read_at_all() -> None:
    message = _message(
        "Your code is 482913", sender="security@greenhouse-alerts.example.test"
    )
    assert (
        select_verification_code(
            [message], sender_domain=ATS_DOMAIN, not_before=NOW - timedelta(minutes=5)
        )
        is None
    )


def test_a_subdomain_of_the_ats_still_counts_as_the_ats() -> None:
    message = _message("Your code is 482913", sender="no-reply@mail.greenhouse.io")
    found = select_verification_code(
        [message], sender_domain=ATS_DOMAIN, not_before=NOW - timedelta(minutes=5)
    )
    assert found is not None and found.code == "482913"


def test_a_code_from_before_the_wall_belongs_to_someone_elses_session() -> None:
    message = _message("Your code is 482913", received_at=NOW - timedelta(hours=2))
    assert (
        select_verification_code(
            [message], sender_domain=ATS_DOMAIN, not_before=NOW - timedelta(minutes=5)
        )
        is None
    )


def test_two_plausible_codes_is_ambiguity_and_ambiguity_stops_the_run() -> None:
    first = _message("Your code is 482913")
    second = _message("Your code is 771204", received_at=NOW + timedelta(seconds=30))
    assert (
        select_verification_code(
            [first, second],
            sender_domain=ATS_DOMAIN,
            not_before=NOW - timedelta(minutes=5),
        )
        is None
    )


def test_two_codes_inside_one_message_is_ambiguity_too() -> None:
    message = _message(
        "Your code is 482913; if it has expired, your new code is 771204."
    )
    assert (
        select_verification_code(
            [message], sender_domain=ATS_DOMAIN, not_before=NOW - timedelta(minutes=5)
        )
        is None
    )


def test_the_single_unambiguous_code_wins() -> None:
    message = _message("Your verification code: 482913")
    found = select_verification_code(
        [message], sender_domain=ATS_DOMAIN, not_before=NOW - timedelta(minutes=5)
    )
    assert found is not None
    assert found.code == "482913"
    assert found.sender == "no-reply@greenhouse.io"


def test_links_stay_on_the_ats_domain_or_are_dropped() -> None:
    body = (
        "Confirm at https://my.greenhouse.io/verify?t=abc or "
        "https://greenhouse-verify.example.test/confirm or "
        "https://greenhouse.io/account/confirm"
    )
    assert extract_links(body, allowed_domain=ATS_DOMAIN) == [
        "https://my.greenhouse.io/verify?t=abc",
        "https://greenhouse.io/account/confirm",
    ]
