from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from app.application.confirmation import MailHeader, find_receipt
from app.application.confirmation.mail_check import extract_reference, looks_like_receipt

CLICK = datetime(2026, 11, 28, 15, 22, tzinfo=UTC)


class Mailbox:
    """An in-memory mailbox that honours the read-only `MailSearch` contract."""

    def __init__(self, headers: Sequence[MailHeader], bodies: dict[str, str] | None = None):
        self.headers = list(headers)
        self.bodies = bodies or {}
        self.queries: list[str] = []
        self.reads: list[str] = []

    async def search(self, *, query: str, since: datetime, limit: int) -> list[MailHeader]:
        self.queries.append(query)
        return [h for h in self.headers if h.received_at >= since][:limit]

    async def read_body(self, message_id: str) -> str:
        self.reads.append(message_id)
        if message_id not in self.bodies:
            raise RuntimeError("no such message")
        return self.bodies[message_id]


def receipt(minutes: int = 1, **overrides: str) -> MailHeader:
    fields = {
        "message_id": "m1",
        "sender": "Witness AI <no-reply@us.greenhouse-mail.io>",
        "subject": "Thank you for applying to Witness AI",
        "snippet": "We received your application for Machine Learning Engineer",
    }
    fields.update(overrides)
    return MailHeader(received_at=CLICK + timedelta(minutes=minutes), **fields)


async def test_an_ats_receipt_naming_the_company_is_found() -> None:
    mail = Mailbox([receipt()], {"m1": "Your application ID: WAI-48213. We will be in touch."})

    found = await find_receipt(mail, company="Witness AI", submitted_at=CLICK)

    assert found is not None
    assert found.message_id == "m1"
    assert found.reference == "WAI-48213"


async def test_only_headers_are_read_until_a_message_matches() -> None:
    unrelated = receipt(subject="Weekly digest", snippet="jobs for you", message_id="m0")
    mail = Mailbox([unrelated])

    assert await find_receipt(mail, company="Witness AI", submitted_at=CLICK) is None
    assert mail.reads == []


async def test_silence_is_not_a_failure() -> None:
    assert await find_receipt(Mailbox([]), company="Witness AI", submitted_at=CLICK) is None


async def test_a_receipt_from_before_the_click_does_not_count() -> None:
    mail = Mailbox([receipt(minutes=-60)])

    assert await find_receipt(mail, company="Witness AI", submitted_at=CLICK) is None


async def test_a_receipt_after_the_window_does_not_count() -> None:
    mail = Mailbox([receipt(minutes=60 * 7)])

    assert await find_receipt(mail, company="Witness AI", submitted_at=CLICK) is None


async def test_the_earliest_receipt_wins() -> None:
    mail = Mailbox([receipt(minutes=30, message_id="late"), receipt(minutes=2, message_id="early")])

    found = await find_receipt(mail, company="Witness AI", submitted_at=CLICK)

    assert found is not None and found.message_id == "early"


async def test_a_body_that_cannot_be_read_still_gives_the_finding() -> None:
    found = await find_receipt(Mailbox([receipt()]), company="Witness AI", submitted_at=CLICK)

    assert found is not None
    assert found.reference is None


def test_another_company_is_not_a_receipt() -> None:
    other = receipt(
        sender="Acme <no-reply@greenhouse-mail.io>",
        subject="Thank you for applying to Acme",
        snippet="Acme got your application",
    )

    assert not looks_like_receipt(other, company="Witness AI")


def test_a_stranger_sender_is_not_a_receipt() -> None:
    spoof = receipt(sender="Recruiter <jobs@random-mailer.example>")

    assert not looks_like_receipt(spoof, company="Witness AI")


def test_the_companys_own_domain_may_send_the_receipt() -> None:
    own = receipt(sender="Talent <talent@witnessai.com>")

    assert looks_like_receipt(own, company="Witness AI")


def test_a_header_without_an_address_is_not_a_receipt() -> None:
    assert not looks_like_receipt(receipt(sender="Witness AI"), company="Witness AI")


def test_a_message_that_does_not_read_like_a_receipt_is_not_one() -> None:
    news = receipt(subject="Witness AI product news", snippet="Our new release")

    assert not looks_like_receipt(news, company="Witness AI")


def test_references_are_read_from_common_phrasings() -> None:
    assert extract_reference("Confirmation number: ABC-12345") == "ABC-12345"
    assert extract_reference("Application ID 98765432") == "98765432"
    assert extract_reference("Thanks for applying!") is None
