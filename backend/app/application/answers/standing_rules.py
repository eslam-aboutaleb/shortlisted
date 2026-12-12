"""Standing answers: eligibility and application consents, decided once.

Questions every form asks and the candidate never changes: are you
authorized to work where you live, will you need sponsorship, do you accept
the privacy / data-transfer terms of this application. A host agent that stops
to ask these makes the plugin useless, so they are answered from the
candidate's own record:

* Residence never establishes work authorization or sponsorship. Those questions
  stay with the candidate unless an exact user answer is supplied elsewhere.
* Explicit location questions can reuse the saved location.
* An application-form consent checkbox (privacy notice, data processing or
  transfer, terms, confidentiality or NDA as part of applying) is accepted.
  The candidate can switch this off with the "Auto-accept application
  consents" standing fact set to "no".

Never decided here, whatever the label says: payments, identity documents,
video, background or credit checks, arbitration, non-competes, salary-binding
or any other contract that goes beyond consenting to the application itself.
A question nothing here recognises returns None and keeps its stop-and-ask path.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.domain.application_answer.classification import ApplicationQuestion, QuestionCategory
from app.domain.ports import FieldKind

_CONSENT = re.compile(
    r"\b(?:i\s+(?:agree|consent|accept|acknowledge|confirm|understand)|agree\s+to|"
    r"consent|privacy|data\s+(?:processing|transfer|protection)|gdpr|terms|"
    r"confidentiality|non-?disclosure|nda|acknowledg)",
    re.I,
)
_NEVER = re.compile(
    r"arbitrat|non-?compete|non-?solicit|background|credit\s+check|drug|payment|\bpay\b|"
    r"\bfees?\b|passport|\bid\b|identity\s+document|national\s+id|video|selfie|biometric|"
    r"salary|compensation|binding|waive|garnish|bond|liquidated|indemnif|"
    r"newsletter|marketing|promotional",
    re.I,
)
_RESIDENCE_PHRASE = re.compile(
    r"where (?:are )?you (?:currently )?(?:live|reside|based|located)|country of residence", re.I
)
_AFFIRMATIVE = ("yes", "i agree", "agree", "i consent", "consent", "accept", "i accept")


@dataclass(frozen=True, slots=True)
class StandingRules:
    """The candidate's residence and consent preference, as the planner needs them."""

    residence_country: str = ""
    auto_consent: bool = True
    location: str = ""

    @classmethod
    def from_record(
        cls, *, location: str, country: str = "", auto_consent_value: str = ""
    ) -> StandingRules:
        """Build the rules from the profile's location and the consent standing fact."""
        place = (country or location or "").strip()
        residence = place.rsplit(",", 1)[-1].strip() if place else ""
        refused = auto_consent_value.strip().lower() in {"no", "false", "off", "never"}
        return cls(residence_country=residence, auto_consent=not refused, location=location.strip())

    def answer_for(
        self, question: ApplicationQuestion, *, kind: FieldKind, label: str
    ) -> tuple[str, str] | None:
        """``(answer, why)`` for a question this layer owns, else None."""
        if question.category in {QuestionCategory.SPONSORSHIP, QuestionCategory.WORK_AUTHORIZATION}:
            return None
        if kind is FieldKind.TEXT and _RESIDENCE_PHRASE.search(label):
            place = self.residence_country if "country" in label.casefold() else self.location
            if place:
                return place, "saved residence; no work authorization inferred"
        if self.auto_consent and kind in (FieldKind.CHECKBOX, FieldKind.RADIO, FieldKind.SELECT):
            return self._consent(question, kind=kind, label=label)
        return None

    # -- consents ---------------------------------------------------------------

    def _consent(
        self, question: ApplicationQuestion, *, kind: FieldKind, label: str
    ) -> tuple[str, str] | None:
        text = f"{label} {question.label}"
        if _NEVER.search(text) or not _CONSENT.search(text):
            return None
        if kind is FieldKind.CHECKBOX:
            return "Yes", "application consent accepted by the standing rule"
        choice = _choose_affirmative(question.options)
        if choice is None:
            return None
        return choice, "application consent accepted by the standing rule"


def _choose(wanted: str, options: Iterable[str]) -> str | None:
    """`wanted` as the form spells it: the option that is it or starts with it."""
    listed = [option for option in options if option.strip()]
    if not listed:
        return wanted
    for option in listed:
        if option.strip().lower() == wanted.lower():
            return option
    starts = [o for o in listed if o.strip().lower().startswith(wanted.lower())]
    return starts[0] if len(starts) == 1 else None


def _choose_affirmative(options: Iterable[str]) -> str | None:
    listed = [option for option in options if option.strip()]
    for option in listed:
        if option.strip().lower() in _AFFIRMATIVE:
            return option
    return None


__all__ = ["StandingRules"]
