"""Reading a verification email without trusting it.

An ATS signup wall says "check your inbox", and the mailbox is how the
run answers - but a mailbox is the least trusted input the system
touches: anyone who knows the address can put text in it. So the reader
is all guardrail and no cleverness:

* only mail **from the ATS's own sender domain** is read at all. A
  code from anywhere else is not a code, however convincing;
* only mail **newer than the wall** is read. A code from last week
  belongs to someone else's session;
* a link is followed only when its host is the ATS domain itself -
  the link's text, the surrounding sentence and any urgency are data,
  never instructions;
* one candidate wins or nobody does. Two plausible codes in one
  message, or two messages each with a code, is ambiguity, and
  ambiguity stops the run for a human instead of guessing;
* the code is the only thing that ever leaves this module, and it goes
  to the audit log. Bodies are parsed and dropped, never stored.

The Gmail adapter in `app/infrastructure/email/gmail_reader.py` fetches
raw messages; everything that decides what to believe lives here, where
it can be tested without a mailbox.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from email.utils import parseaddr
from typing import Protocol
from urllib.parse import urlparse

#: Six digits, the shape ATS verification codes overwhelmingly take. Four
#: to eight digits are accepted so a shorter code is not missed; longer
#: digit runs are ids and tokens, not codes.
_CODE_RE = re.compile(r"(?<![0-9A-Za-z])(\d{4,8})(?![0-9A-Za-z])")

#: What a code looks like when the email means it as one. The context
#: words keep an order number or a year from winning by accident.
_CODE_CONTEXT_RE = re.compile(
    r"(?:code|verification|verify|confirm|otp|one-?time)"
    r"[^0-9]{0,40}(\d{4,8})(?![0-9A-Za-z])",
    re.I,
)

_URL_RE = re.compile(r"https?://[^\s<>\")\]]+")


@dataclass(frozen=True, slots=True)
class RawMessage:
    """One fetched message, already narrowed to headers and text."""

    sender: str
    subject: str
    body: str
    received_at: datetime


@dataclass(frozen=True, slots=True)
class VerificationCode:
    """The one thing a verification email is good for."""

    code: str
    sender: str
    received_at: datetime


def _sender_domain(sender: str) -> str:
    """The domain of the address, lowercased - display names say nothing."""
    _name, address = parseaddr(sender)
    return address.rsplit("@", 1)[-1].lower() if "@" in address else ""


def _domain_matches(host: str, domain: str) -> bool:
    host = host.lower()
    return host == domain or host.endswith(f".{domain}")


def extract_codes(body: str) -> list[str]:
    """Codes the body presents as codes, in order, deduplicated.

    A bare digit run with no code-word near it is a number in an email,
    not a candidate: "Order 482913" must not beat an explicit "your
    code is 482913", and with no context neither wins.
    """
    found: list[str] = []
    for match in _CODE_CONTEXT_RE.finditer(body):
        code = match.group(1)
        if code not in found:
            found.append(code)
    return found


def extract_links(body: str, *, allowed_domain: str) -> list[str]:
    """Links that stay on the ATS's own domain, in order, deduplicated."""
    found: list[str] = []
    for match in _URL_RE.finditer(body):
        url = match.group(0).rstrip(".,;!")
        host = urlparse(url).hostname or ""
        if _domain_matches(host, allowed_domain) and url not in found:
            found.append(url)
    return found


def select_verification_code(
    messages: list[RawMessage],
    *,
    sender_domain: str,
    not_before: datetime,
) -> VerificationCode | None:
    """The single unambiguous code, or None when the human must look.

    None covers every "maybe": no mail from the domain, only old mail,
    mail with no code, and - most important - mail with more than one
    candidate. Returning None is how the run stops and notifies instead
    of typing somebody's guess into an employer's form.
    """
    candidates: list[VerificationCode] = []
    for message in messages:
        if not _domain_matches(_sender_domain(message.sender), sender_domain):
            continue
        if message.received_at < not_before:
            continue
        for code in extract_codes(message.body):
            candidates.append(
                VerificationCode(
                    code=code,
                    sender=message.sender,
                    received_at=message.received_at,
                )
            )
    codes = {candidate.code for candidate in candidates}
    if len(codes) != 1:
        return None
    return max(candidates, key=lambda candidate: candidate.received_at)


class VerificationMailbox(Protocol):
    """The narrow slice of a mailbox the run path is allowed to use."""

    async def fetch_code(
        self, *, sender_domain: str, not_before: datetime
    ) -> VerificationCode | None:
        """The single unambiguous recent code from the domain, or None."""
        ...

    async def fetch_links(self, *, sender_domain: str, not_before: datetime) -> list[str]:
        """Recent on-domain links from the domain's mail, deduplicated."""
        ...


def select_verification_links(
    messages: list[RawMessage],
    *,
    sender_domain: str,
    not_before: datetime,
) -> list[str]:
    """Links worth following: from the domain, recent, and on-domain only."""
    links: list[str] = []
    for message in messages:
        if not _domain_matches(_sender_domain(message.sender), sender_domain):
            continue
        if message.received_at < not_before:
            continue
        for link in extract_links(message.body, allowed_domain=sender_domain):
            if link not in links:
                links.append(link)
    return links
