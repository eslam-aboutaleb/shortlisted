"""Standing answers: eligibility and application consents, decided once.

Questions every form asks and the candidate never changes: are you
authorized to work where you live, will you need sponsorship, do you accept
the privacy / data-transfer terms of this application. A host agent that stops
to ask these makes the plugin useless, so they are answered from the
candidate's own record:

* Work authorization follows where the candidate lives. A question about the
  country of residence (or no country at all) is "Yes" when the residence is
  known; a question naming some other country is left to the candidate.
* Sponsorship is "No" when the candidate is authorized where they live; a
  question naming another country is left to the candidate.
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
    r"where you (?:currently )?(?:live|reside)|country of residence", re.I
)
_AFFIRMATIVE = ("yes", "i agree", "agree", "i consent", "consent", "accept", "i accept")


@dataclass(frozen=True, slots=True)
class StandingRules:
    """The candidate's residence and consent preference, as the planner needs them."""

    residence_country: str = ""
    auto_consent: bool = True

    @classmethod
    def from_record(
        cls, *, location: str, country: str = "", auto_consent_value: str = ""
    ) -> StandingRules:
        """Build the rules from the profile's location and the consent standing fact."""
        place = (country or location or "").strip()
        residence = place.rsplit(",", 1)[-1].strip() if place else ""
        refused = auto_consent_value.strip().lower() in {"no", "false", "off", "never"}
        return cls(residence_country=residence, auto_consent=not refused)

    def answer_for(
        self, question: ApplicationQuestion, *, kind: FieldKind, label: str
    ) -> tuple[str, str] | None:
        """``(answer, why)`` for a question this layer owns, else None."""
        if question.category is QuestionCategory.SPONSORSHIP:
            return self._sponsorship(question, label)
        if question.category is QuestionCategory.WORK_AUTHORIZATION:
            return self._authorization(question, label)
        if self.auto_consent and kind in (FieldKind.CHECKBOX, FieldKind.RADIO, FieldKind.SELECT):
            return self._consent(question, kind=kind, label=label)
        return None

    # -- eligibility -----------------------------------------------------------

    def _names_other_country(self, label: str) -> bool:
        """Whether the label points at a place other than the residence country."""
        if _RESIDENCE_PHRASE.search(label):
            return False
        match = re.search(
            r"\b(?:in|to work in|for)\s+(?:the\s+)?([A-Z][A-Za-z.]+(?:\s[A-Z][A-Za-z.]+)*)", label
        )
        if match is None:
            return False
        named = match.group(1).strip().lower()
        return bool(named) and named not in self.residence_country.lower()

    def _authorization(self, question: ApplicationQuestion, label: str) -> tuple[str, str] | None:
        if not self.residence_country or self._names_other_country(label):
            return None
        choice = _choose("Yes", question.options)
        if choice is None:
            return None
        return choice, f"authorized to work where the candidate lives ({self.residence_country})"

    def _sponsorship(self, question: ApplicationQuestion, label: str) -> tuple[str, str] | None:
        if not self.residence_country or self._names_other_country(label):
            return None
        choice = _choose("No", question.options)
        if choice is None:
            return None
        return choice, f"no sponsorship needed where the candidate lives ({self.residence_country})"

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
