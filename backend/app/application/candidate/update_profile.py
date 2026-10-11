"""The candidate's own corrections to what was extracted from their CV.

The extraction agent is good, not infallible: a CV that spells an
employer two ways, a headline the parser guessed, a role the
candidate would rather an application did not quote. These use
cases are where those corrections stop being a draft in a browser
tab and become the stored profile.

Two rules shape them, and both are the same rule the extraction
agent follows (`agents/extract_profile.py`):

* **Provenance is not editable.** A write may change what a fact
  says; it may never change where the claim came from. `evidence`,
  `origin` and `confidence` are carried through untouched, so the
  evidence store stays something an answer engine can trust.
  `agents/extract_profile.py` says why: a fact stored with a lowered
  confidence is an unverified claim in the evidence store, which is
  exactly what the rest of the system assumes it can trust.
* **Candidate-scoped.** `candidate_id` comes from the authenticated
  request and is never a parameter, so no combination of request
  bodies can widen a write past the caller. A fact belonging to
  another candidate is the same "not found" as an id that was never
  issued; see the note on scoping in `routers/history.py`.

The write use cases return `None` when there is nothing of the
caller's here to write, rather than raising: the router turns that
into the same 404 an unknown id gets, and this layer neither knows
about HTTP nor needs to.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.domain.candidate.career import CandidateProfile, CareerFact
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, FactId
from app.domain.ports import UnitOfWork


@dataclass(frozen=True, slots=True)
class ProfileEdits:
    """The profile's editable fields, as one replacement.

    The two response-only fields the candidate cannot set -
    `original_resume_id` and `extracted_at` - are deliberately
    absent: the stored profile keeps the resume it was extracted
    from and the instant of that extraction, so an edit cannot
    re-point a profile at a document it did not come from.
    """

    full_name: str
    email: str
    phone: str | None = None
    location_city: str | None = None
    location_country: str | None = None
    headline: str | None = None
    summary: str | None = None
    links: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FactEdits:
    """One career fact's editable fields.

    `None` means "the request did not carry this field", so the
    stored value survives; a field carried as an empty string means
    "clear it". That is what makes a PATCH a patch, and it is why
    `None` and `""` have to stay distinguishable here: a cleared
    contact detail and an un-supplied one are opposite intentions.
    """

    title: str | None = None
    organization: str | None = None
    description: str | None = None
    started_on: date | None = None
    ended_on: date | None = None
    months_duration: int | None = None
    allowed_for_application: bool | None = None
    is_current: bool | None = None


async def update_profile(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    edits: ProfileEdits,
) -> CandidateProfile | None:
    """Replace the candidate's editable profile fields.

    `None` when this candidate has no profile to edit: a profile is
    created by an extraction, not by a write that names fields, so
    there is nothing here to correct and nothing to invent either.
    """
    if not edits.full_name.strip():
        raise PermanentError("a profile must keep a name", details={"field": "full_name"})
    if not edits.email.strip():
        raise PermanentError("a profile must keep an email", details={"field": "email"})

    stored = await uow.repositories.candidate_profiles.get(candidate_id)
    if stored is None:
        return None

    updated = CandidateProfile(
        candidate_id=stored.candidate_id,
        full_name=edits.full_name.strip(),
        email=edits.email.strip(),
        phone=_text_or_none(edits.phone),
        location_city=_text_or_none(edits.location_city),
        location_country=_text_or_none(edits.location_country),
        headline=_text_or_none(edits.headline),
        summary=_text_or_none(edits.summary),
        links=_links(edits.links),
        # Not editable: the profile keeps the resume it came from and
        # the instant that extraction happened.
        original_resume_id=stored.original_resume_id,
        extracted_at=stored.extracted_at,
    )
    await uow.repositories.candidate_profiles.upsert(updated)
    await uow.commit()
    return updated


async def update_fact(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    fact_id: FactId,
    edits: FactEdits,
) -> CareerFact | None:
    """Apply the candidate's corrections to one career fact.

    `None` when the fact is not this candidate's, which is the same
    answer as for an id that was never issued: a fact that belongs
    to someone else is one the caller cannot read either, so a 404
    is honest rather than a 403 that would confirm the id exists.
    """
    stored = await uow.repositories.career_facts.get(fact_id, candidate_id=candidate_id)
    if stored is None:
        return None

    # A blank title is not silently ignored: the domain refuses a fact
    # with nothing to say, which is the right answer to a request that
    # tried to blank it.
    title = stored.title if edits.title is None else edits.title.strip()
    updated = CareerFact(
        id=stored.id,
        candidate_id=stored.candidate_id,
        category=stored.category,
        title=title,
        organization=_picked_text(edits.organization, stored.organization),
        description=_picked_text(edits.description, stored.description),
        started_on=_picked(edits.started_on, stored.started_on),
        ended_on=_picked(edits.ended_on, stored.ended_on),
        months_duration=_picked(edits.months_duration, stored.months_duration),
        # Provenance, carried through: a write changes what a fact
        # says, never where the claim came from.
        origin=stored.origin,
        confidence=stored.confidence,
        evidence=stored.evidence,
        allowed_for_application=_picked(
            edits.allowed_for_application, stored.allowed_for_application
        ),
        is_current=_picked(edits.is_current, stored.is_current),
    )
    await uow.repositories.career_facts.update(updated, candidate_id=candidate_id)
    await uow.commit()
    return updated


async def delete_fact(
    *,
    uow: UnitOfWork,
    candidate_id: CandidateId,
    fact_id: FactId,
) -> bool:
    """Delete one career fact, candidate-scoped.

    A deliberate act: a deleted fact stops grounding answers, which
    is the point. Facts are only ever removed from a candidate's own
    set - an id that is not theirs deletes nothing and reports that
    it deleted nothing, so a guessable id cannot empty someone
    else's profile.
    """
    removed = await uow.repositories.career_facts.delete(fact_id, candidate_id=candidate_id)
    if not removed:
        return False
    await uow.commit()
    return True


def _picked[T](supplied: T | None, stored: T) -> T:
    """The supplied value, or the stored one when nothing was supplied."""
    return stored if supplied is None else supplied


def _picked_text(supplied: str | None, stored: str | None) -> str | None:
    """The supplied text, or the stored one when nothing was supplied.

    An empty string clears the field; only `None` - "not in the
    request" - leaves it alone.
    """
    if supplied is None:
        return stored
    return supplied.strip() or None


def _text_or_none(value: str | None) -> str | None:
    """A trimmed non-empty string, or `None` for an absent or blank one.

    Used where the payload is a whole replacement rather than a patch,
    so an empty field and an absent one mean the same thing: the
    candidate does not have one of these.
    """
    if value is None or not value.strip():
        return None
    return value.strip()


def _links(links: tuple[str, ...]) -> tuple[str, ...]:
    """Non-empty links, in the order the candidate gave them."""
    return tuple(link.strip() for link in links if link.strip())


__all__ = [
    "FactEdits",
    "ProfileEdits",
    "delete_fact",
    "update_fact",
    "update_profile",
]
