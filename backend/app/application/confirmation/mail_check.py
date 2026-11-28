"""Read-only receipt check: did the ATS email us after the submit click?

A submit that could not be confirmed on the page stays `SUBMISSION_UNCERTAIN`.
The employer's applicant tracking system usually sends a receipt, so a mailbox
can settle it. Two rules shape this module:

* Headers first. A search returns sender, subject and date only; a message
  body is read for one matched message, and only to pull a reference number.
* Silence is not failure. No receipt in the window gives `None`, and the
  application stays uncertain. This module never decides that a submit failed.

The mailbox itself sits behind `MailSearch`, so any Gmail MCP server, or a
later OAuth reader, can sit behind the same contract.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

#: Sender domains of the ATS vendors that mail applicants. A sender matches on
#: the domain or any subdomain of it (`no-reply@us.greenhouse-mail.io`).
ATS_SENDER_DOMAINS: frozenset[str] = frozenset(
    {
        "greenhouse.io",
        "greenhouse-mail.io",
        "lever.co",
        "hire.lever.co",
        "ashbyhq.com",
        "workablemail.com",
        "workable.com",
        "smartrecruiters.com",
        "recruitee.com",
        "breezy.hr",
        "bamboohr.com",
        "teamtailor.com",
        "jobvite.com",
        "icims.com",
    }
)

_RECEIPT_WORDS = (
    "thank you for applying",
    "thanks for applying",
    "thank you for your application",
    "thanks for your application",
    "application received",
    "we received your application",
    "your application to",
    "your application for",
    "application confirmation",
    "applying to",
    "applying for",
)

_REFERENCE = re.compile(
    r"(?:reference|confirmation|application)\s*(?:number|no\.?|id|code|#)\s*[:#]?\s*"
    r"([A-Za-z0-9][A-Za-z0-9-]{4,39})",
    re.IGNORECASE,
)

#: A receipt cannot predate the click; a little slack covers clock skew.
_CLOCK_SLACK = timedelta(minutes=2)
_DEFAULT_WINDOW = timedelta(hours=6)


@dataclass(frozen=True, slots=True)
class MailHeader:
    """What a mailbox search returns for one message. No body."""

    message_id: str
    sender: str
    subject: str
    received_at: datetime
    snippet: str = ""


class MailSearch(Protocol):
    """The read-only mailbox contract the checker depends on."""

    async def search(self, *, query: str, since: datetime, limit: int) -> Sequence[MailHeader]: ...

    async def read_body(self, message_id: str) -> str: ...


@dataclass(frozen=True, slots=True)
class ReceiptFinding:
    """A message that is the ATS receipt for one application."""

    message_id: str
    sender: str
    subject: str
    received_at: datetime
    reference: str | None


def _sender_domain(sender: str) -> str:
    match = re.search(r"@([A-Za-z0-9.-]+)", sender)
    return match.group(1).lower().rstrip(".") if match else ""


def _is_ats_domain(domain: str) -> bool:
    return any(domain == ats or domain.endswith("." + ats) for ats in ATS_SENDER_DOMAINS)


def _company_token(company: str) -> str:
    """The company name as one lowercase run, for loose containment tests."""
    return re.sub(r"[^a-z0-9]+", "", company.lower())


def _mentions(text: str, company: str) -> bool:
    token = _company_token(company)
    return bool(token) and token in re.sub(r"[^a-z0-9]+", "", text.lower())


def looks_like_receipt(header: MailHeader, *, company: str) -> bool:
    """Whether a header is a receipt for this company's application.

    All three must hold: the sender is an ATS (or the company's own domain),
    the company is named in the sender, subject or snippet, and the subject or
    snippet reads like an application receipt.
    """
    domain = _sender_domain(header.sender)
    if not domain:
        return False
    from_company = _mentions(domain.split(".")[0], company) if _company_token(company) else False
    if not (_is_ats_domain(domain) or from_company):
        return False
    haystack = f"{header.sender} {header.subject} {header.snippet}"
    if not _mentions(haystack, company):
        return False
    text = f"{header.subject} {header.snippet}".lower()
    return any(word in text for word in _RECEIPT_WORDS)


def extract_reference(body: str) -> str | None:
    """A reference or confirmation number from a receipt body, if it states one."""
    match = _REFERENCE.search(body)
    return match.group(1) if match else None


async def find_receipt(
    mail: MailSearch,
    *,
    company: str,
    submitted_at: datetime,
    window: timedelta = _DEFAULT_WINDOW,
    limit: int = 20,
) -> ReceiptFinding | None:
    """The earliest receipt for `company` inside the window after the click.

    Returns `None` when nothing matches: the caller leaves the application
    uncertain. A body read that fails still yields the finding, without a
    reference, because the headers already prove the receipt.
    """
    query = f'"{company}" (application OR applying OR applied)'
    headers = await mail.search(query=query, since=submitted_at - _CLOCK_SLACK, limit=limit)
    earliest = submitted_at - _CLOCK_SLACK
    latest = submitted_at + window
    matches = sorted(
        (
            header
            for header in headers
            if earliest <= header.received_at <= latest
            and looks_like_receipt(header, company=company)
        ),
        key=lambda header: header.received_at,
    )
    if not matches:
        return None
    best = matches[0]
    try:
        reference = extract_reference(await mail.read_body(best.message_id))
    except Exception:  # headers already prove the receipt; the body is a bonus
        reference = None
    return ReceiptFinding(
        message_id=best.message_id,
        sender=best.sender,
        subject=best.subject,
        received_at=best.received_at,
        reference=reference,
    )
