"""The host labels references; locally stored text supplies every claim."""

from dataclasses import replace

import pytest
from tests.unit.application.answers.test_host_answers_derived import (
    _CANDIDATE,
    _RESUME,
    _document,
)

from app.application.candidate.host_parse import (
    _lines,
    prepare_cv_parse,
    record_cv_parse,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.infrastructure.db.uow import InMemoryUnitOfWork

pytestmark = pytest.mark.unit


def document():
    return replace(_document(), text=_document().text + "\nme@example.test\n")


async def test_parse_roundtrip_uses_refs_and_cached_task_omits_cv():
    async with InMemoryUnitOfWork() as uow:
        doc = document()
        await uow.repositories.resumes.add(doc)
        await uow.commit()
        task = await prepare_cv_parse(uow, _CANDIDATE, _RESUME)
        assert task["next_cursor"] is None
        assert task["draft_profile"]["email"] == "me@example.test"
        assert sum(len(x["text"]) for x in task["lines"]) <= 6000
        refs = [x["id"] for x in task["lines"] if "LangGraph" in x["text"]]
        args = {
            "content_hash": doc.content_hash,
            "fields": {},
            "facts": [{"category": "skill", "line_ids": refs}],
        }
        result = await record_cv_parse(uow, _CANDIDATE, _RESUME, **args)
        assert result["saved_facts"] == 1
        await record_cv_parse(uow, _CANDIDATE, _RESUME, **args)
        facts = await uow.repositories.career_facts.list_for_candidate(candidate_id=_CANDIDATE)
        assert len(facts) == 1
        for span in facts[0].evidence:
            assert doc.text[span.start : span.end] == span.excerpt
        cached = await prepare_cv_parse(uow, _CANDIDATE, _RESUME)
        assert cached["already_parsed"] and "lines" not in cached
        assert "lines" in await prepare_cv_parse(uow, _CANDIDATE, _RESUME, force=True)


@pytest.mark.parametrize(
    "changes",
    [
        {"content_hash": "stale"},
        {"fields": {"full_name": "Invented Person"}},
        {"fields": {"nationality": "Egyptian"}},
        {"facts": [{"category": "skill", "line_ids": [99999]}]},
        {
            "facts": [
                {
                    "category": "skill",
                    "line_ids": [0],
                    "title": "Invented Kubernetes expertise",
                }
            ]
        },
        {"facts": []},
    ],
)
async def test_invalid_parse_cannot_replace_profile(changes):
    async with InMemoryUnitOfWork() as uow:
        await uow.repositories.resumes.add(document())
        await uow.commit()
        args = {
            "content_hash": "h",
            "fields": {},
            "facts": [{"category": "skill", "line_ids": [4]}],
        }
        args.update(changes)
        with pytest.raises(PermanentError):
            await record_cv_parse(uow, _CANDIDATE, _RESUME, **args)
        assert await uow.repositories.candidate_profiles.get(_CANDIDATE) is None


async def test_foreign_candidate_cannot_read_or_save_cv():
    async with InMemoryUnitOfWork() as uow:
        await uow.repositories.resumes.add(document())
        await uow.commit()
        other = CandidateId("foreign")
        with pytest.raises(PermanentError, match="owned CV"):
            await prepare_cv_parse(uow, other, _RESUME)
        with pytest.raises(PermanentError, match="owned CV"):
            await record_cv_parse(uow, other, _RESUME, content_hash="h", fields={}, facts=[])


async def test_long_cv_is_paged_without_losing_characters():
    async with InMemoryUnitOfWork() as uow:
        doc = replace(document(), text="Long Name\nme@example.test\n" + "Python " * 3000)
        await uow.repositories.resumes.add(doc)
        await uow.commit()
        cursor = 0
        collected = []
        while True:
            page = await prepare_cv_parse(uow, _CANDIDATE, _RESUME, cursor=cursor)
            assert sum(len(x["text"]) for x in page["lines"]) <= 6000
            collected.extend(page["lines"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert [x["text"] for x in collected] == [x["text"] for x in _lines(doc.text)]


async def test_latest_cv_needs_no_host_supplied_identifier():
    async with InMemoryUnitOfWork() as uow:
        await uow.repositories.resumes.add(document())
        await uow.commit()
        task = await prepare_cv_parse(uow, _CANDIDATE)
        assert task["resume_id"] == str(_RESUME)


async def test_replacing_cv_invalidates_cached_profile():
    from datetime import UTC, datetime, timedelta

    async with InMemoryUnitOfWork() as uow:
        doc = document()
        await uow.repositories.resumes.add(doc)
        await uow.commit()
        await record_cv_parse(
            uow,
            _CANDIDATE,
            _RESUME,
            content_hash="h",
            fields={},
            facts=[{"category": "skill", "line_ids": [4]}],
        )
        await uow.repositories.resumes.update(
            replace(
                doc,
                content_hash="new",
                uploaded_at=datetime.now(UTC) + timedelta(seconds=1),
            )
        )
        await uow.commit()
        task = await prepare_cv_parse(uow, _CANDIDATE)
        assert task["already_parsed"] is False
        assert task["content_hash"] == "new"


def test_professional_links_are_copied_locally_without_host_fields():
    from app.application.candidate.host_parse import cv_profile_links

    assert cv_profile_links(
        "linkedin.com/in/example | github.com/example\nhttps://github.com/example"
    ) == ("linkedin.com/in/example", "github.com/example", "https://github.com/example")
