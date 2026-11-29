"""Host-proposed CV edits: validated against the real CV, nothing saved on refusal."""

from __future__ import annotations

from dataclasses import replace

import pytest
from tests.integration.test_jobs_api import _job
from tests.unit.application.resume.test_render import _FakeRenderer, _FakeStorage, _FakeValidator
from tests.unit.application.resume.test_tailoring import _CANDIDATE_ID, _document

from app.application.resume.tailor_for_job import (
    deterministic_operations,
    echoed_runs,
    prepare_host_tailoring,
    tailor_resume_with_operations,
)
from app.domain.common.errors import PermanentError
from app.domain.resume import ReorderBullets, bullet_ids, extract_blocks
from app.infrastructure.db.uow import InMemoryUnitOfWork

pytestmark = pytest.mark.unit

_CV = """\
SUMMARY
Engineer with 5 years of Python experience building APIs.

EXPERIENCE
Senior Engineer at Acme, where I built the billing platform.
- Led a team of 5 engineers
- Built APIs for 1000 users with FastAPI
- Wrote Terraform modules

SKILLS
- Python
- FastAPI
"""


def _posting():
    return replace(
        _job(_CANDIDATE_ID, 1, title="Python Engineer"),
        description_text="You will own the FastAPI services and keep latency low for everyone.",
        requirements=("FastAPI", "Kubernetes"),
        preferred_requirements=(),
        skills=(),
    )


async def _seed(uow):
    document = _document(_CV)
    job = _posting()
    await uow.repositories.resumes.add(document)
    await uow.repositories.jobs.upsert(job)
    await uow.commit()
    return document, job


async def _run(uow, document, job, **kwargs):
    renderer, storage = _FakeRenderer(), _FakeStorage()
    result = await tailor_resume_with_operations(
        uow=uow,
        storage=storage,
        renderer=renderer,
        ats_validator=_FakeValidator(),
        candidate_id=_CANDIDATE_ID,
        resume_id=document.id,
        job_id=job.id,
        raw_operations=kwargs.pop("raw_operations", None),
        **kwargs,
    )
    return result, storage


def test_echo_lint_flags_posting_sentences_not_the_cvs_own_words() -> None:
    posting = "you will own the fastapi services and keep latency low"
    own = "Built APIs for 1000 users with FastAPI"
    assert echoed_runs("I will own the fastapi services and keep latency low", posting, own)
    assert not echoed_runs("Owned FastAPI services, latency stayed low", posting, own)
    # A run the block already contains is the candidate's own wording.
    assert not echoed_runs(own, "built apis for 1000 users with fastapi", own)


def test_deterministic_order_puts_posting_skills_first_and_keeps_ties_stable() -> None:
    operations = deterministic_operations(_CV, ["FastAPI"])
    block = next(b for b in extract_blocks(_CV) if b.heading == "EXPERIENCE")
    ids = bullet_ids(block)
    assert operations == (ReorderBullets(block_id=block.id, bullet_ids=(ids[1], ids[0], ids[2])),)
    assert deterministic_operations(_CV, ["Nothing here"]) == ()


async def test_task_lists_blocks_and_splits_keywords_by_what_the_cv_names() -> None:
    async with InMemoryUnitOfWork() as uow:
        document, job = await _seed(uow)
        task = await prepare_host_tailoring(
            uow=uow, candidate_id=_CANDIDATE_ID, resume_id=document.id, job_id=job.id
        )
    assert "FastAPI" in task["keywords"]["on_cv"]
    assert "Kubernetes" in task["keywords"]["not_on_cv"]
    assert {b["heading"] for b in task["cv_blocks"]} >= {"EXPERIENCE", "SKILLS"}
    assert "reword" in task["allowed_operations"]


async def test_host_reorder_saves_a_variant_and_leaves_the_original() -> None:
    async with InMemoryUnitOfWork() as uow:
        document, job = await _seed(uow)
        block = next(b for b in extract_blocks(_CV) if b.heading == "EXPERIENCE")
        ids = bullet_ids(block)
        raw = [
            {
                "type": "reorder_bullets",
                "block_id": block.id,
                "bullet_ids": [ids[2], ids[1], ids[0]],
            }
        ]
        result, storage = await _run(uow, document, job, raw_operations=raw)
        original = await uow.repositories.resumes.get(document.id, candidate_id=_CANDIDATE_ID)
    assert original.text == _CV
    assert result.resume.parent_resume_id == document.id
    assert storage.objects


async def test_refused_lists_save_nothing() -> None:
    async with InMemoryUnitOfWork() as uow:
        document, job = await _seed(uow)
        block = next(b for b in extract_blocks(_CV) if b.heading == "EXPERIENCE")
        bad_lists = [
            [{"type": "reorder_bullets", "block_id": "nope", "bullet_ids": ["a"]}],
            [
                {
                    "type": "reword",
                    "block_id": block.id,
                    "replacement_text": block.text.replace("1000", "9000"),
                }
            ],
            [
                {
                    "type": "reword",
                    "block_id": block.id,
                    "replacement_text": block.text
                    + "\nown the FastAPI services and keep latency low for everyone",
                }
            ],
            [],
        ]
        for raw in bad_lists:
            with pytest.raises(PermanentError):
                await _run(uow, document, job, raw_operations=raw)
        stored = await uow.repositories.resumes.get(document.id, candidate_id=_CANDIDATE_ID)
    assert stored.text == _CV


async def test_deterministic_mode_reorders_and_a_noop_is_reported() -> None:
    async with InMemoryUnitOfWork() as uow:
        document, job = await _seed(uow)
        result, _ = await _run(uow, document, job, deterministic=True)
        assert result.resume.parent_resume_id == document.id
        flat = replace(job, requirements=("Zig",))
        await uow.repositories.jobs.upsert(flat)
        with pytest.raises(PermanentError):
            await _run(uow, document, flat, deterministic=True)
