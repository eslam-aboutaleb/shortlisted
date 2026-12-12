"""Standing facts: one store for the host agent's recorded answers and the dashboard."""

from __future__ import annotations

import pytest
from tests.unit.application.answers.test_host_answers_derived import (
    _CANDIDATE,
    _RESUME,
    _job,
    _seed,
)

from app.application.answers import standing_facts as sf
from app.application.answers.host_answers import record_answers

pytestmark = pytest.mark.unit

_HEADER = "Eslam Ehab\nAI Engineer\nme@example.test | +20 100 000 0000 | Cairo, Egypt\n"


def test_cv_without_a_nationality_line_gives_no_nationality() -> None:
    found = sf.derive_from_cv(_HEADER + "Experience\nBuilt things.\n")
    assert "nationality" not in found
    assert found["location"][0] == "Cairo, Egypt"


def test_cv_with_a_nationality_line_gives_it() -> None:
    found = sf.derive_from_cv(
        _HEADER + "Nationality: Egyptian\nLanguages: Arabic (native), English (fluent)\n"
    )
    assert found["nationality"][0] == "Egyptian"
    assert found["languages"][0].startswith("Arabic")


@pytest.mark.parametrize(
    ("title", "key"),
    [
        ("What is your gender?", "gender"),
        ("Are you open to relocation?", "open_relocate"),
        ("Are you comfortable working remotely?", "open_remote"),
        ("Open to remote work", "open_remote"),
        ("What is your notice period?", "notice_period"),
        ("Do you need visa sponsorship?", "work_authorization"),
        ("How many years of experience in Python?", None),
    ],
)
def test_slot_matching(title: str, key: str | None) -> None:
    slot = sf.slot_for_title(title)
    assert (slot.key if slot else None) == key


def test_description_roundtrip() -> None:
    text = sf._compose("Male", "user", "said so")
    assert sf.parse_description(text) == ("Male", "user")
    assert sf.parse_description(sf._compose("Cairo", "cv", "header")) == ("Cairo", "cv")
    assert sf.parse_description("plain") == ("plain", "user")


async def test_host_answer_shows_on_dashboard_and_edit_wins() -> None:
    job = _job()
    async with _seed(job) as uow:
        await record_answers(
            uow=uow,
            candidate_id=_CANDIDATE,
            resume_id=_RESUME,
            job_id=job.id,
            questions=[{"id": "n", "label": "What is your notice period?", "kind": "text"}],
            answers=[
                {
                    "question_id": "n",
                    "basis": "user_stated",
                    "answer": "30 days",
                    "note": "He said: 30 days",
                }
            ],
        )
        await uow.commit()
        view = await sf.list_standing_facts(uow, _CANDIDATE)
        notice = next(s for s in view["slots"] if s["key"] == "notice_period")
        assert (notice["value"], notice["source"]) == ("30 days", "user")
        edited = await sf.set_standing_fact(uow, _CANDIDATE, "notice_period", "Immediate")
        assert edited["value"] == "Immediate"
        await uow.commit()
        again = await sf.list_standing_facts(uow, _CANDIDATE)
        assert (
            next(s for s in again["slots"] if s["key"] == "notice_period")["value"] == "Immediate"
        )
        assert await sf.clear_standing_fact(uow, _CANDIDATE, "notice_period") == 1


async def test_cv_fill_never_overwrites_a_stated_value() -> None:
    job = _job()
    async with _seed(job) as uow:
        await sf.set_standing_fact(uow, _CANDIDATE, "location", "Alexandria, Egypt")
        await uow.commit()
        await sf.fill_from_cv(uow, _CANDIDATE)
        view = await sf.list_standing_facts(uow, _CANDIDATE)
        assert (
            next(s for s in view["slots"] if s["key"] == "location")["value"] == "Alexandria, Egypt"
        )


async def test_host_cv_facts_need_a_real_quote_and_never_overwrite() -> None:
    from app.domain.common.errors import PermanentError

    job = _job()
    async with _seed(job) as uow:
        with pytest.raises(PermanentError):
            await sf.record_cv_facts(
                uow,
                _CANDIDATE,
                [{"label": "Languages", "value": "French", "evidence_quote": "fluent French"}],
            )
        await sf.set_standing_fact(uow, _CANDIDATE, "languages", "Arabic, English")
        await uow.commit()
        result = await sf.record_cv_facts(
            uow,
            _CANDIDATE,
            [
                {"label": "Languages", "value": "Arabic", "evidence_quote": "Senior AI Fullstack"},
                {
                    "label": "Target role",
                    "value": "Senior AI Fullstack",
                    "evidence_quote": "Senior AI Fullstack",
                },
            ],
        )
        await uow.commit()
        assert result == {"saved": ["Target role"], "kept_existing": ["Languages"]}
        view = await sf.list_standing_facts(uow, _CANDIDATE)
        assert (
            next(s for s in view["slots"] if s["key"] == "languages")["value"] == "Arabic, English"
        )
        other = next(o for o in view["other"] if o["label"] == "Target role")
        assert (other["value"], other["source"]) == ("Senior AI Fullstack", "cv")


@pytest.mark.parametrize(
    ("label", "value", "quote"),
    [
        ("Languages", "French", "Senior AI Fullstack"),
        ("Nationality", "Aboutaleb", "Eslam Ehab Aboutaleb"),
        ("Work authorization", "VALEO", "VALEO AI4ALL"),
    ],
)
async def test_host_cv_fact_rejects_unrelated_evidence(label, value, quote) -> None:
    from app.domain.common.errors import PermanentError

    async with _seed(_job()) as uow:
        with pytest.raises(PermanentError):
            await sf.record_cv_facts(
                uow, _CANDIDATE, [{"label": label, "value": value, "evidence_quote": quote}]
            )
        assert not await sf._user_facts(uow, _CANDIDATE)


async def test_host_cv_fact_requires_the_requested_owned_resume() -> None:
    from app.domain.common.errors import PermanentError
    from app.domain.common.ids import ResumeId

    async with _seed(_job()) as uow:
        with pytest.raises(PermanentError, match="owned CV"):
            await sf.record_cv_facts(
                uow,
                _CANDIDATE,
                [
                    {
                        "label": "Role",
                        "value": "Senior AI Fullstack",
                        "evidence_quote": "Senior AI Fullstack",
                    }
                ],
                resume_id=ResumeId("missing-resume"),
            )


@pytest.mark.parametrize(
    ("city", "country", "expected"),
    [("Cairo", "Egypt", "Cairo, Egypt"), (None, "Egypt", "Egypt"), (None, None, "")],
)
async def test_dashboard_with_saved_candidate_profile(city, country, expected) -> None:
    from app.domain.candidate.career import CandidateProfile

    async with _seed(_job()) as uow:
        await uow.repositories.candidate_profiles.upsert(
            CandidateProfile(
                candidate_id=_CANDIDATE,
                full_name="Test Candidate",
                email="candidate@example.test",
                location_city=city,
                location_country=country,
            )
        )
        await uow.commit()
        view = await sf.list_standing_facts(uow, _CANDIDATE)
        location = next(slot for slot in view["slots"] if slot["key"] == "location")
        assert location["value"] == expected
        assert all(slot["key"] != "nationality" or not slot["value"] for slot in view["slots"])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Languages\nEnglish | Arabic\n", "English | Arabic"),
        (
            "Languages:\n\nEnglish (fluent)\nArabic (native)\nEducation\nMBA",
            "English (fluent) | Arabic (native)",
        ),
        ("Languages: Arabic, English\nExperience\nPython", "Arabic, English"),
        ("Skills\nPython programming languages\n", None),
        ("Languages\nEducation\nMBA", None),
    ],
)
def test_languages_support_inline_and_section_layouts(text, expected) -> None:
    result = sf.derive_from_cv(text).get("languages")
    assert (result[0] if result else None) == expected


async def test_dashboard_prefills_original_cv_language_section_and_preserves_user_edit() -> None:
    from dataclasses import replace

    from tests.unit.application.answers.test_host_answers_derived import _document

    from app.domain.common.ids import ResumeId
    from app.domain.resume.resume import ResumeKind

    async with _seed(_job()) as uow:
        original = replace(_document(), text=_HEADER + "Languages\nEnglish | Arabic\n")
        await uow.repositories.resumes.add(original)
        await uow.repositories.resumes.add(
            replace(
                original,
                id=ResumeId("tailored"),
                label="Tailored test",
                kind=ResumeKind.TAILORED,
                parent_resume_id=original.id,
                text="Languages\nFrench\n",
            )
        )
        await uow.commit()
        view = await sf.list_standing_facts(uow, _CANDIDATE)
        language = next(slot for slot in view["slots"] if slot["key"] == "languages")
        assert (language["value"], language["source"]) == ("English | Arabic", "cv")
        await uow.commit()  # The dashboard GET commits automatically filled facts.
        await sf.set_standing_fact(uow, _CANDIDATE, "languages", "Arabic, English (fluent)")
        await uow.commit()
        again = await sf.list_standing_facts(uow, _CANDIDATE)
        language = next(slot for slot in again["slots"] if slot["key"] == "languages")
        assert (language["value"], language["source"]) == ("Arabic, English (fluent)", "user")


def test_only_explicit_logistics_are_prefilled() -> None:
    found = sf.derive_from_cv(_HEADER + "Notice period: 30 days\nOpen to remote work: Yes\n")
    assert found["notice_period"][0] == "30 days"
    assert found["open_remote"][0] == "Yes"
    for key in ("nationality", "work_authorization", "gender", "expected_rate", "availability"):
        assert key not in found
