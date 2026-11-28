"""Host answers: every basis, every refusal, the question schema and pending answers."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from tests.unit.application.answers.test_host_answers_derived import (
    _CANDIDATE,
    _RESUME,
    _job,
    _seed,
)

from app.application.answers.host_answers import (
    answer_pending,
    prepare_answer_task,
    record_answers,
)
from app.domain.candidate.career import CareerFact, FactCategory, FactOrigin
from app.domain.common.errors import PermanentError
from app.domain.common.ids import FactId

pytestmark = pytest.mark.unit

_KEY = b"k" * 32
_TEXT = {"id": "why", "label": "Why do you want this job?", "kind": "textarea"}
_NOTE = "Follows from the CV work on agents"


async def _record(questions, answers, *, job=None, facts=(), key=None):
    job = job or _job()
    async with _seed(job) as uow:
        for fact in facts:
            await uow.repositories.career_facts.add(fact)
        await uow.commit()
        result = await record_answers(
            uow=uow,
            candidate_id=_CANDIDATE,
            resume_id=_RESUME,
            job_id=job.id,
            questions=questions,
            answers=answers,
            signing_key=key,
        )
        await uow.commit()
        stored = await uow.repositories.career_facts.list_for_candidate(candidate_id=_CANDIDATE)
        return result, list(stored)


@pytest.mark.parametrize(
    ("questions", "message"),
    [
        ([], "between 1 and"),
        ([{"id": "", "label": "x"}], "id and a label"),
        ([{"id": "a", "label": ""}], "id and a label"),
        ([{"id": "a", "label": "A?"}, {"id": "a", "label": "B?"}], "repeated"),
        ([{"id": "a", "label": "A?", "kind": "slider"}], "unknown question kind"),
        ([{"id": "a", "label": "A?", "kind": "radio", "options": ["only"]}], "needs its options"),
    ],
)
async def test_malformed_questions_are_refused(questions, message) -> None:
    with pytest.raises(PermanentError, match=message):
        await _record(questions, [])


async def test_too_many_questions_are_refused() -> None:
    many = [{"id": f"q{i}", "label": f"Question {i}?"} for i in range(41)]
    with pytest.raises(PermanentError, match="between 1 and"):
        await _record(many, [])


async def test_answer_plumbing_refusals() -> None:
    q = [_TEXT]
    with pytest.raises(PermanentError, match="unknown question"):
        await _record(q, [{"question_id": "zzz", "basis": "unknown"}])
    dup = {"question_id": "why", "basis": "unknown", "answer": ""}
    with pytest.raises(PermanentError, match="answered twice"):
        await _record(q, [dup, dup])
    with pytest.raises(PermanentError, match="needs an answer"):
        await _record(q, [])
    with pytest.raises(PermanentError, match="unknown basis"):
        await _record(q, [{"question_id": "why", "basis": "vibes", "answer": "x"}])


async def test_optional_questions_are_skipped_and_required_ones_go_to_the_user() -> None:
    questions = [
        {"id": "opt", "label": "Anything else to add?", "required": False},
        {"id": "req", "label": "Why do you want this job?"},
    ]
    result, _ = await _record(
        questions,
        [
            {"question_id": "opt", "basis": "unknown", "answer": ""},
            {"question_id": "req", "basis": "unknown", "answer": ""},
        ],
    )
    assert result["skipped_optional"] == ["opt"]
    assert [n["question_id"] for n in result["needs_user"]] == ["req"]
    assert result["complete"] is False
    assert "resume_token" not in result["needs_user"][0]
    keyed, _ = await _record(
        questions,
        [
            {"question_id": "opt", "basis": "unknown", "answer": ""},
            {"question_id": "req", "basis": "unknown", "answer": ""},
        ],
        key=_KEY,
    )
    assert keyed["needs_user"][0]["resume_token"]
    assert keyed["needs_user"][0]["revision"]


async def test_restricted_questions_are_the_users_to_answer() -> None:
    q = [{"id": "g", "label": "What is your gender?", "kind": "text"}]
    result, _ = await _record(q, [{"question_id": "g", "basis": "inferred", "answer": "male"}])
    assert result["needs_user"][0]["reason"].startswith("EEO")


async def test_answer_shape_refusals() -> None:
    radio = [{"id": "r", "label": "Can you start soon?", "kind": "radio", "options": ["Yes", "No"]}]
    with pytest.raises(PermanentError, match="not one of the question's options"):
        await _record(radio, [{"question_id": "r", "basis": "inferred", "answer": "Maybe"}])
    with pytest.raises(PermanentError, match="too long"):
        await _record(
            [_TEXT],
            [{"question_id": "why", "basis": "inferred", "answer": "x" * 4001, "note": _NOTE}],
        )
    with pytest.raises(PermanentError, match="quotation marks"):
        await _record(
            [_TEXT],
            [{"question_id": "why", "basis": "inferred", "answer": 'He said "hi"', "note": _NOTE}],
        )


async def test_inferred_answers() -> None:
    result, _ = await _record(
        [_TEXT],
        [{"question_id": "why", "basis": "inferred", "answer": "I build agents.", "note": _NOTE}],
    )
    assert result["ready_for_form"] == {"why": "I build agents."}
    assert result["complete"] is True
    with pytest.raises(PermanentError, match="needs a note"):
        await _record(
            [_TEXT], [{"question_id": "why", "basis": "inferred", "answer": "I build agents."}]
        )
    checkable = [{"id": "d", "label": "What is your GPA?", "kind": "text"}]
    out, _ = await _record(
        checkable, [{"question_id": "d", "basis": "inferred", "answer": "3.9", "note": _NOTE}]
    )
    assert out["needs_user"][0]["reason"].startswith("A checkable fact")


async def test_profile_answers_need_a_real_quote() -> None:
    answers = [
        {
            "question_id": "why",
            "basis": "profile",
            "answer": "I design multi-agent systems.",
            "evidence_quote": "Designed multi-agent AI systems using Google ADK and LangGraph.",
        }
    ]
    result, _ = await _record([_TEXT], answers)
    assert result["ready_for_form"]["why"] == "I design multi-agent systems."
    for quote in ("", "Invented on a Tuesday"):
        bad = [{**answers[0], "evidence_quote": quote}]
        with pytest.raises(PermanentError, match="not present in the stored CV"):
            await _record([_TEXT], bad)


async def test_profile_facts_the_user_allowed_count_as_evidence() -> None:
    allowed = CareerFact(
        id=FactId("f1"),
        candidate_id=_CANDIDATE,
        category=FactCategory.EXPERIENCE,
        title="Staff engineer",
        organization="Acme",
        description="Led the billing rewrite",
        started_on=date(2020, 1, 1),
        months_duration=24,
        origin=FactOrigin.USER,
    )
    hidden = CareerFact(
        id=FactId("f2"),
        candidate_id=_CANDIDATE,
        category=FactCategory.ACHIEVEMENT,
        title="Secret thing",
        origin=FactOrigin.USER,
        allowed_for_application=False,
    )
    answers = [
        {
            "question_id": "why",
            "basis": "profile",
            "answer": "I led a rewrite.",
            "evidence_quote": "Led the billing rewrite",
        }
    ]
    result, _ = await _record([_TEXT], answers, facts=(allowed, hidden))
    assert result["ready_for_form"]["why"] == "I led a rewrite."
    task = await _task(facts=(allowed, hidden))
    lines = task["untrusted_profile_facts"]
    assert len(lines) == 1 and "Staff engineer at Acme" in lines[0]
    assert "(2020-01-01 to present)" in lines[0] and "24 months" in lines[0]


async def _task(*, facts=(), questions=None):
    job = _job()
    async with _seed(job) as uow:
        for fact in facts:
            await uow.repositories.career_facts.add(fact)
        await uow.commit()
        return await prepare_answer_task(
            uow=uow,
            candidate_id=_CANDIDATE,
            resume_id=_RESUME,
            job_id=job.id,
            questions=questions or [_TEXT],
        )


async def test_the_task_describes_each_question() -> None:
    task = await _task(
        questions=[
            _TEXT,
            {"id": "c", "label": "Pick one", "kind": "select", "options": ["A", "B"]},
        ]
    )
    by_id = {q["id"]: q for q in task["questions"]}
    assert by_id["why"]["answer_format"].startswith("text, at most")
    assert by_id["c"]["answer_format"] == "exactly one of options"
    assert task["next_step"].startswith("Call submit_answers")


async def test_job_posting_and_market_answers_are_flagged() -> None:
    job = _job()
    quote = "Train and fine-tune LLMs"
    flagged, _ = await _record(
        [_TEXT],
        [
            {
                "question_id": "why",
                "basis": "job_posting",
                "answer": "The posting says I train LLMs.",
                "evidence_quote": quote,
            }
        ],
        job=job,
    )
    assert flagged["proposed_for_user_review"] and flagged["flags"][0]["basis"] == "job_posting"
    with pytest.raises(PermanentError, match="posting evidence"):
        await _record(
            [_TEXT],
            [
                {
                    "question_id": "why",
                    "basis": "job_posting",
                    "answer": "x",
                    "evidence_quote": "not in the posting",
                }
            ],
        )
    rate = [{"id": "rate", "label": "Expected hourly rate?", "kind": "text"}]
    ok, _ = await _record(
        rate,
        [
            {
                "question_id": "rate",
                "basis": "market",
                "answer": "20 USD",
                "note": "Remote rates: https://example.test/rates",
            }
        ],
    )
    assert ok["proposed_for_user_review"] == {"rate": "20 USD"}
    for note, message in (
        ("short", "needs a note of at least"),
        ("a long note with no link", "source URLs"),
    ):
        with pytest.raises(PermanentError, match=message):
            await _record(
                rate,
                [{"question_id": "rate", "basis": "market", "answer": "20 USD", "note": note}],
            )


async def test_bank_basis_needs_the_banked_answer() -> None:
    with pytest.raises(PermanentError, match="not the one banked"):
        await _record([_TEXT], [{"question_id": "why", "basis": "bank", "answer": "Because."}])


async def test_user_stated_answers_are_saved_as_facts_and_updated_in_place() -> None:
    edu = [{"id": "e", "label": "What is your highest degree?", "kind": "text"}]
    exp = [
        {"id": "x", "label": "How many years did you work at your last employer?", "kind": "text"}
    ]
    other = [{"id": "o", "label": "Do you have a portfolio?", "kind": "text"}]
    for questions, qid, category in (
        (edu, "e", FactCategory.EDUCATION),
        (exp, "x", FactCategory.EXPERIENCE),
        (other, "o", FactCategory.ACHIEVEMENT),
    ):
        answer = {
            "question_id": qid,
            "basis": "user_stated",
            "answer": "Master's",
            "note": "He told me: Master's",
        }
        result, facts = await _record(questions, [answer])
        assert result["complete"] is True
        mine = [f for f in facts if f.origin is FactOrigin.USER]
        assert [f.category for f in mine] == [category]
    with pytest.raises(PermanentError, match="needs a note quoting"):
        await _record(
            other,
            [{"question_id": "o", "basis": "user_stated", "answer": "Yes", "note": "short"}],
        )


async def test_a_second_user_statement_updates_the_same_fact() -> None:
    job = _job()
    question = [{"id": "e", "label": "What is your highest degree?", "kind": "text"}]
    async with _seed(job) as uow:
        for value in ("Master's", "PhD"):
            await record_answers(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                questions=question,
                answers=[
                    {
                        "question_id": "e",
                        "basis": "user_stated",
                        "answer": value,
                        "note": f"He told me: {value}",
                    }
                ],
            )
            await uow.commit()
        facts = await uow.repositories.career_facts.list_for_candidate(candidate_id=_CANDIDATE)
        mine = [f for f in facts if f.origin is FactOrigin.USER]
        assert len(mine) == 1 and "PhD" in (mine[0].description or "")


async def test_answer_pending_round_trip_and_stale_tokens() -> None:
    job = _job()
    question = {"id": "why", "label": "Why do you want this job?", "kind": "text"}
    async with _seed(job) as uow:
        first = await record_answers(
            uow=uow,
            candidate_id=_CANDIDATE,
            resume_id=_RESUME,
            job_id=job.id,
            questions=[question],
            answers=[{"question_id": "why", "basis": "unknown", "answer": ""}],
            signing_key=_KEY,
        )
        pending = first["needs_user"][0]
        item: dict[str, Any] = {
            "question": question,
            "resume_token": pending["resume_token"],
            "answer": "Because I like agents.",
            "note": "He said: because I like agents",
        }
        done = await answer_pending(
            uow=uow,
            candidate_id=_CANDIDATE,
            resume_id=_RESUME,
            job_id=job.id,
            items=[item],
            signing_key=_KEY,
        )
        assert done["ready_for_form"] == {"why": "Because I like agents."}
        stale = {**item, "question": {**question, "label": "A different question?"}}
        with pytest.raises(PermanentError, match="stale"):
            await answer_pending(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                items=[stale],
                signing_key=_KEY,
            )
        with pytest.raises(PermanentError, match="stale"):
            await answer_pending(
                uow=uow,
                candidate_id=_CANDIDATE,
                resume_id=_RESUME,
                job_id=job.id,
                items=[{**item, "resume_token": "forged"}],
                signing_key=_KEY,
            )
