"""The candidate's standing facts: the vague form answers he gives once.

Gender, remote and relocation, work authorization, availability, notice
period and the like. One store serves everyone: a USER career fact whose
title is the question and whose description is `value (source: detail)`.
The host agent writes it through `record_answers` (user_stated), the
dashboard reads and edits it, and a CV scan fills the slots the CV itself
supports. Nothing here guesses: a CV-derived value needs a line of the CV
behind it, and nationality needs a line that says nationality or citizenship.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.domain.candidate.career import CareerFact, FactCategory, FactOrigin
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, FactId, ResumeId
from app.domain.ports import UnitOfWork
from app.domain.resume.resume import ResumeKind

SOURCE_USER = "stated by the user"
SOURCE_CV = "from CV"
_PARSE = re.compile(
    r"^(?P<value>.*?)\s*\((?P<source>stated by the user|from CV)(?::\s*(?P<note>.*))?\)\s*$", re.S
)


@dataclass(frozen=True, slots=True)
class Slot:
    key: str
    label: str
    pattern: re.Pattern[str]
    hint: str


def _slot(key: str, label: str, pattern: str, hint: str) -> Slot:
    return Slot(key, label, re.compile(pattern, re.I), hint)


#: Order matters: the first slot whose pattern matches a title owns it.
SLOTS: tuple[Slot, ...] = (
    _slot(
        "auto_consent",
        "Auto-accept application consents",
        r"auto-accept application consents",
        "Yes (default) accepts privacy, data-transfer, terms and NDA checkboxes on an "
        "application form. No makes the agent stop and ask.",
    ),
    _slot("gender", "Gender", r"\bgender\b|\bsex\b", "Used only for forms that ask."),
    _slot("ethnicity", "Ethnicity", r"ethnic|\brace\b", "Used only for forms that ask."),
    _slot(
        "nationality",
        "Nationality / citizenship",
        r"nationalit|citizen",
        "Only from your CV if it says so.",
    ),
    _slot(
        "work_authorization",
        "Work authorization",
        r"work authori[sz]ation|right to work|work permit|\bvisa\b|sponsorship",
        "For example: authorized to work in Egypt; needs sponsorship elsewhere.",
    ),
    _slot(
        "location",
        "Location / country of residence",
        r"\blocation\b|country of residence|where are you (?:based|located)",
        "",
    ),
    _slot("languages", "Languages", r"languages? (?:spoken|you speak)|^languages?$|fluen", ""),
    _slot("open_remote", "Open to remote work", r"\bremote", "Yes or no."),
    _slot("open_relocate", "Open to relocate", r"relocat", "Yes or no."),
    _slot("in_person", "Willing to meet in person", r"in[- ]person|on-?site meet", "Yes or no."),
    _slot("notice_period", "Notice period", r"notice", "For example: 30 days."),
    _slot(
        "expected_rate",
        "Expected rate / salary",
        r"hourly rate|expected (?:salary|rate|compensation)|salary expect",
        "",
    ),
    _slot(
        "availability", "Availability / start date", r"availab|start date|hours per week|commit", ""
    ),
)
SLOT_BY_KEY = {slot.key: slot for slot in SLOTS}


def slot_for_title(title: str) -> Slot | None:
    return next((slot for slot in SLOTS if slot.pattern.search(title)), None)


def parse_description(description: str | None) -> tuple[str, str]:
    """(value, source) from a stored description; unmarked text counts as stated."""
    text = (description or "").strip()
    match = _PARSE.match(text)
    if match is None:
        return text, "user"
    return match.group("value").strip(), "cv" if match.group("source") == SOURCE_CV else "user"


def _compose(value: str, source: str, note: str) -> str:
    label = SOURCE_CV if source == "cv" else SOURCE_USER
    return f"{value} ({label}: {note})" if note else f"{value} ({label})"


def _clean(value: str) -> str:
    cleaned = " ".join(value.split())
    if not cleaned:
        raise PermanentError("a value is required")
    if len(cleaned) > 300:
        raise PermanentError("keep it under 300 characters")
    return cleaned


# --- CV derivation ---------------------------------------------------------

_NATIONALITY = re.compile(
    r"(?im)^\s*(?:nationality|citizenship)\s*[:\-]\s*(?P<v>[A-Za-z][A-Za-z .'-]{2,40})\s*$"
    r"|\bcitizen of (?P<c>[A-Z][A-Za-z .'-]{2,40}?)(?:[.,;\n]|$)"
)
_AUTH = re.compile(
    r"(?im)^.*\b(?:authori[sz]ed to work in|work permit|work authori[sz]ation|right to work)\b.*$"
)
_LANG_LINE = re.compile(r"(?im)^[ \t]*languages?[ \t]*[:\-][ \t]*(?P<v>[^\r\n]+)$")
_SECTION_END = re.compile(
    r"(?i)^(?:professional summary|summary|professional experience|work experience|experience|"
    r"technical skills|skills|education|certifications?|projects?|references|interests)\s*:?$"
)
_EXPLICIT_SLOTS = {
    "open_remote": r"open to remote work|remote work",
    "open_relocate": r"open to relocat(?:e|ion)|willing to relocate|relocation",
    "in_person": r"willing to meet in person",
    "notice_period": r"notice period",
    "expected_rate": r"expected (?:salary|rate|compensation)|salary expectation",
    "availability": r"availability|available from|start date",
}


def _language_section(cv_text: str) -> tuple[str, str] | None:
    lines = cv_text.splitlines()
    for index, line in enumerate(lines):
        if not re.fullmatch(r"\s*languages?\s*:?\s*", line, re.I):
            continue
        entries: list[str] = []
        for following in lines[index + 1 : index + 7]:
            text = following.strip()
            if not text:
                if entries:
                    break
                continue
            if _SECTION_END.fullmatch(text) or len(text) > 150:
                break
            entries.append(text)
        value = " | ".join(entries)
        if value and len(value) <= 300:
            return value, "\n".join([line, *entries])
    return None


_LOCATION = re.compile(r"(?m)^.*\|\s*(?P<loc>[A-Z][A-Za-z .'-]+,\s*[A-Z][A-Za-z .'-]+)\s*$")


def derive_from_cv(cv_text: str, profile_location: str = "") -> dict[str, tuple[str, str]]:
    """slot key -> (value, evidence line); only what the CV text supports."""
    found: dict[str, tuple[str, str]] = {}
    head = "\n".join(cv_text.splitlines()[:12])
    location = profile_location.strip()
    if location:
        found["location"] = (location, location)
    else:
        match = _LOCATION.search(head)
        if match:
            found["location"] = (match.group("loc").strip(), match.group(0).strip())
    nat = _NATIONALITY.search(cv_text)
    if nat:
        value = (nat.group("v") or nat.group("c") or "").strip()
        if value:
            found["nationality"] = (value, nat.group(0).strip())
    auth = _AUTH.search(cv_text)
    if auth:
        found["work_authorization"] = (auth.group(0).strip()[:200], auth.group(0).strip())
    lang = _LANG_LINE.search(cv_text)
    if lang:
        found["languages"] = (lang.group("v").strip()[:200], lang.group(0).strip())
    else:
        section = _language_section(cv_text)
        if section:
            found["languages"] = section
    for key, labels in _EXPLICIT_SLOTS.items():
        match = re.search(rf"(?im)^\s*(?:{labels})\s*:\s*([^\r\n]+)$", cv_text)
        if match and len(match.group(1).strip()) <= 300:
            found[key] = (match.group(1).strip(), match.group(0).strip())
    return found


# --- store -----------------------------------------------------------------


async def _user_facts(uow: UnitOfWork, candidate_id: CandidateId) -> list[CareerFact]:
    facts = await uow.repositories.career_facts.list_for_candidate(candidate_id=candidate_id)
    return [fact for fact in facts if fact.origin is FactOrigin.USER]


async def _latest_cv(uow: UnitOfWork, candidate_id: CandidateId) -> str:
    documents = await uow.repositories.resumes.list_for_candidate(candidate_id=candidate_id)
    originals = [document for document in documents if document.kind is ResumeKind.ORIGINAL]
    document = max(
        originals,
        key=lambda doc: doc.uploaded_at or datetime.min.replace(tzinfo=UTC),
        default=None,
    )
    if document is None or document.is_scanned:
        return ""
    return document.text or ""


async def fill_from_cv(uow: UnitOfWork, candidate_id: CandidateId) -> list[CareerFact]:
    """Fill empty slots the CV supports. Never touches a slot that already has a value."""
    cv_text = await _latest_cv(uow, candidate_id)
    if not cv_text:
        return []
    profile = await uow.repositories.candidate_profiles.get(candidate_id)
    location = (
        ", ".join(part for part in (profile.location_city, profile.location_country) if part)
        if profile is not None
        else ""
    )
    derived = derive_from_cv(cv_text, location)
    facts = await _user_facts(uow, candidate_id)
    taken = {slot.key for fact in facts if (slot := slot_for_title(fact.title))}
    added: list[CareerFact] = []
    for key, (value, evidence) in derived.items():
        if key in taken:
            continue
        slot = SLOT_BY_KEY[key]
        fact = CareerFact(
            id=FactId(str(uuid4())),
            candidate_id=candidate_id,
            category=FactCategory.ACHIEVEMENT,
            title=slot.label,
            description=_compose(_clean(value), "cv", evidence[:160]),
            origin=FactOrigin.USER,
        )
        await uow.repositories.career_facts.add(fact)
        added.append(fact)
    return added


def _view(fact: CareerFact, slot: Slot | None) -> dict[str, Any]:
    value, source = parse_description(fact.description)
    return {
        "key": slot.key if slot else str(fact.id),
        "fact_id": str(fact.id),
        "label": slot.label if slot else fact.title,
        "value": value,
        "source": source,
    }


async def list_standing_facts(uow: UnitOfWork, candidate_id: CandidateId) -> dict[str, Any]:
    added = await fill_from_cv(uow, candidate_id)
    facts = await _user_facts(uow, candidate_id)
    known = {fact.id for fact in facts}
    facts += [fact for fact in added if fact.id not in known]
    by_slot: dict[str, CareerFact] = {}
    other: list[dict[str, Any]] = []
    for fact in facts:
        slot = slot_for_title(fact.title)
        if slot is None:
            other.append(_view(fact, None))
        elif slot.key not in by_slot:
            by_slot[slot.key] = fact
    slots = []
    for slot in SLOTS:
        held = by_slot.get(slot.key)
        view = (
            _view(held, slot)
            if held
            else {"key": slot.key, "fact_id": None, "label": slot.label, "value": "", "source": ""}
        )
        slots.append({**view, "hint": slot.hint})
    return {"slots": slots, "other": other}


async def set_standing_fact(
    uow: UnitOfWork, candidate_id: CandidateId, key: str, value: str
) -> dict[str, Any]:
    """Edit or fill a slot (by slot key) or an other-answer (by fact id); the user's word wins."""
    text = _clean(value)
    facts = await _user_facts(uow, candidate_id)
    slot = SLOT_BY_KEY.get(key)
    if slot is not None:
        current = next((f for f in facts if slot_for_title(f.title) is slot), None)
    else:
        current = next((f for f in facts if str(f.id) == key), None)
        if current is None:
            raise PermanentError("no such fact")
    description = _compose(text, "user", "edited on the dashboard")
    if current is not None:
        saved = await uow.repositories.career_facts.update(
            replace(current, description=description), candidate_id=candidate_id
        )
        fact = saved or current
    else:
        assert slot is not None
        fact = await uow.repositories.career_facts.add(
            CareerFact(
                id=FactId(str(uuid4())),
                candidate_id=candidate_id,
                category=FactCategory.ACHIEVEMENT,
                title=slot.label,
                description=description,
                origin=FactOrigin.USER,
            )
        )
    return _view(fact, slot)


async def clear_standing_fact(uow: UnitOfWork, candidate_id: CandidateId, key: str) -> int:
    facts = await _user_facts(uow, candidate_id)
    slot = SLOT_BY_KEY.get(key)
    target = next(
        (f for f in facts if (slot_for_title(f.title) is slot if slot else str(f.id) == key)), None
    )
    if target is None:
        return 0
    return int(await uow.repositories.career_facts.delete(target.id, candidate_id=candidate_id))


def _fold(text: str) -> str:
    return " ".join(text.casefold().split())


async def record_cv_facts(
    uow: UnitOfWork,
    candidate_id: CandidateId,
    facts: list[dict[str, Any]],
    *,
    resume_id: ResumeId | None = None,
) -> dict[str, Any]:
    """The host adds facts it read in the CV. Each needs a verbatim CV quote.

    Saved as "from CV", editable on the dashboard. A fact whose slot or title
    already has a value is kept as it is: what the user stated is never replaced.
    """
    if resume_id is None:
        text = await _latest_cv(uow, candidate_id)
    else:
        document = await uow.repositories.resumes.get(resume_id, candidate_id=candidate_id)
        if document is None:
            raise PermanentError("no owned CV exists for the requested resume")
        text = document.text or ""
    cv_text = _fold(text)
    if not cv_text:
        raise PermanentError("no CV text is stored to read facts from")
    existing = await _user_facts(uow, candidate_id)
    taken_slots = {slot.key for f in existing if (slot := slot_for_title(f.title))}
    taken_titles = {_fold(f.title) for f in existing}
    saved: list[str] = []
    kept: list[str] = []
    for item in facts:
        label = _clean(str(item.get("label", "")))
        value = _clean(str(item.get("value", "")))
        quote = _fold(str(item.get("evidence_quote", "")))
        if len(quote) < 4 or quote not in cv_text:
            raise PermanentError(
                "a CV fact needs a verbatim quote from the CV", details={"label": label}
            )
        slot = slot_for_title(label)
        if (slot and slot.key in taken_slots) or _fold(label) in taken_titles:
            kept.append(label)
            continue
        if _fold(value) not in quote:
            raise PermanentError(
                "a CV fact value must occur in its evidence quote", details={"label": label}
            )
        if slot and slot.key in {"nationality", "work_authorization"}:
            derived = derive_from_cv(str(item.get("evidence_quote", ""))).get(slot.key)
            if derived is None or _fold(value) not in _fold(derived[0]):
                raise PermanentError(
                    "the CV quote must explicitly state nationality or work authorization",
                    details={"label": label},
                )
        fact = CareerFact(
            id=FactId(str(uuid4())),
            candidate_id=candidate_id,
            category=FactCategory.ACHIEVEMENT,
            title=slot.label if slot else label[:200],
            description=_compose(value, "cv", str(item.get("evidence_quote", ""))[:160]),
            origin=FactOrigin.USER,
        )
        await uow.repositories.career_facts.add(fact)
        if slot:
            taken_slots.add(slot.key)
        taken_titles.add(_fold(fact.title))
        saved.append(label)
    return {"saved": saved, "kept_existing": kept}
