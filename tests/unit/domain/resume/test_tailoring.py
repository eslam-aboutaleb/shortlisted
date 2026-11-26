"""Tailoring operations and claim-level truthfulness (§2.4.4, §2.4.7).

Tailoring may only reorder, emphasise and reword what the CV
already says. Every test here pins one of those guarantees: an
unknown block id, a new claim, or a changed number is a
`PermanentError`, never a silently tailored CV.
"""

from __future__ import annotations

import pytest

from app.domain.common.errors import PermanentError
from app.domain.resume.tailoring import (
    ContentBlock,
    EmphasizeProject,
    ReorderBullets,
    ReorderSkills,
    Reword,
    apply_operations,
    bullet_ids,
    extract_blocks,
    validate_operations,
)
from app.domain.resume.validation import validate_claims

pytestmark = pytest.mark.unit

_CV_TEXT = """\
SUMMARY
Engineer with 5 years of Python experience building APIs.

EXPERIENCE
Senior Engineer at Acme, where I built the billing platform.
- Built APIs for 1000 users
- Led a team of 5 engineers

PROJECTS
- RAG chatbot with 2000 documents

SKILLS
- Python
- FastAPI
"""

#: A block with a heading, prose, bullets and a trailing
#: skill line, so every operation type has something to target.
_SOURCE_BLOCK = ContentBlock(
    id="block-1",
    heading="EXPERIENCE",
    text=(
        "Senior Engineer at Acme\n"
        "- Built APIs for 1000 users\n"
        "- Led a team of 5 engineers\n"
        "- Python experience"
    ),
)


def _blocks() -> tuple[ContentBlock, ...]:
    return extract_blocks(_CV_TEXT)


def _by_id(blocks: tuple[ContentBlock, ...]) -> dict[str, ContentBlock]:
    return {block.id: block for block in blocks}


def _block_with_heading(blocks: tuple[ContentBlock, ...], heading: str) -> ContentBlock:
    return next(block for block in blocks if block.heading == heading)


class TestExtractBlocks:
    def test_each_headed_section_is_a_block(self) -> None:
        assert [block.heading for block in _blocks()] == [
            "SUMMARY",
            "EXPERIENCE",
            "PROJECTS",
            "SKILLS",
        ]

    def test_every_source_line_survives_in_a_block(self) -> None:
        rendered = "\n".join(block.rendered for block in _blocks())
        for line in _CV_TEXT.splitlines():
            if line.strip():
                assert line.strip() in rendered

    def test_block_ids_are_unique_and_stable(self) -> None:
        first = _blocks()
        second = extract_blocks(_CV_TEXT)
        ids = [block.id for block in first]
        assert len(ids) == len(set(ids))
        assert ids == [block.id for block in second]

    def test_bullets_are_addressable_within_their_block(self) -> None:
        experience = _block_with_heading(_blocks(), "EXPERIENCE")
        assert bullet_ids(experience) == (f"{experience.id}:0", f"{experience.id}:1")

    def test_empty_text_has_no_blocks(self) -> None:
        assert extract_blocks("") == ()


class TestValidateOperations:
    def test_unknown_block_id_is_rejected(self) -> None:
        with pytest.raises(PermanentError) as exc_info:
            validate_operations(
                (ReorderSkills(skill_block_ids=("block-99",)),),
                _by_id(_blocks()),
            )
        assert exc_info.value.details["block_id"] == "block-99"

    def test_a_reorder_bullets_operation_must_list_the_blocks_bullets(self) -> None:
        blocks = _blocks()
        experience = _block_with_heading(blocks, "EXPERIENCE")
        with pytest.raises(PermanentError):
            validate_operations(
                (
                    ReorderBullets(
                        block_id=experience.id,
                        bullet_ids=(f"{experience.id}:0",),
                    ),
                ),
                _by_id(blocks),
            )

    def test_a_reorder_bullets_operation_must_not_invent_bullet_ids(self) -> None:
        blocks = _blocks()
        experience = _block_with_heading(blocks, "EXPERIENCE")
        with pytest.raises(PermanentError):
            validate_operations(
                (
                    ReorderBullets(
                        block_id=experience.id,
                        bullet_ids=(
                            f"{experience.id}:0",
                            f"{experience.id}:1",
                            f"{experience.id}:2",
                        ),
                    ),
                ),
                _by_id(blocks),
            )

    def test_a_reorder_skills_operation_must_not_list_a_block_twice(self) -> None:
        blocks = _blocks()
        skills = _block_with_heading(blocks, "SKILLS")
        with pytest.raises(PermanentError):
            validate_operations(
                (ReorderSkills(skill_block_ids=(skills.id, skills.id)),),
                _by_id(blocks),
            )

    def test_a_request_to_add_new_content_is_rejected(self) -> None:
        """ "Add Kubernetes experience" can only be honoured if the
        source already says Kubernetes - which it does not."""
        with pytest.raises(PermanentError) as exc_info:
            validate_operations(
                (
                    Reword(
                        block_id=_SOURCE_BLOCK.id,
                        replacement_text="Senior Engineer at Acme with Kubernetes",
                    ),
                ),
                {_SOURCE_BLOCK.id: _SOURCE_BLOCK},
            )
        assert exc_info.value.details["word"] == "kubernetes"

    def test_a_reword_that_changes_a_number_is_blocked(self) -> None:
        with pytest.raises(PermanentError) as exc_info:
            validate_operations(
                (
                    Reword(
                        block_id=_SOURCE_BLOCK.id,
                        replacement_text=(
                            "Senior Engineer at Acme\n"
                            "- Built APIs for 1000 users\n"
                            "- Led a team of 10 engineers\n"
                            "- Python experience"
                        ),
                    ),
                ),
                {_SOURCE_BLOCK.id: _SOURCE_BLOCK},
            )
        assert exc_info.value.details["violations"] == ["10"]

    def test_a_reword_preserving_numbers_is_allowed(self) -> None:
        replacement = (
            "Senior Engineer at Acme\n"
            "- Led a team of 5 engineers\n"
            "- Built APIs for 1000 users\n"
            "- Python experience"
        )
        validate_operations(
            (Reword(block_id=_SOURCE_BLOCK.id, replacement_text=replacement),),
            {_SOURCE_BLOCK.id: _SOURCE_BLOCK},
        )

    def test_an_empty_replacement_is_rejected(self) -> None:
        with pytest.raises(PermanentError):
            validate_operations(
                (Reword(block_id=_SOURCE_BLOCK.id, replacement_text="   "),),
                {_SOURCE_BLOCK.id: _SOURCE_BLOCK},
            )

    def test_an_empty_operation_list_is_valid(self) -> None:
        validate_operations((), _by_id(_blocks()))


#: A block that names no two-character technology, so the guard has to
#: refuse one a reword tries to add.
_NO_SHORT_TOKEN_BLOCK = ContentBlock(
    id="block-plain",
    heading="EXPERIENCE",
    text=(
        "Senior Engineer at Acme\n"
        "- Cut p99 latency by moving hot paths to the edge\n"
        "- Led a team of 5 engineers"
    ),
)

#: The same block, saying Go. A reword may reuse the abbreviations the
#: source already contains.
_GO_BLOCK = ContentBlock(
    id="block-go",
    heading="EXPERIENCE",
    text=(
        "Senior Engineer at Acme\n"
        "- Cut p99 latency by moving hot paths to Go\n"
        "- Led a team of 5 engineers"
    ),
)


class TestNoveltyGuardCoversShortTokens:
    """Two characters is not noise.

    `Go`, `AI`, `ML`, `UX`, `QA`, `CI` and `CD` are exactly the technologies a
    reword could introduce, and the guard used to drop every token of two
    characters or fewer, so a reintroduced one passed as if the source had
    said it. Numeric claims stay guarded by `validate_claims`, which compares
    them as multisets.
    """

    @pytest.mark.parametrize("token", ["go", "ai", "ci", "qa", "ux"])
    def test_a_reintroduced_short_tech_token_is_rejected(self, token: str) -> None:
        replacement = (
            "Senior Engineer at Acme\n"
            f"- Cut p99 latency by moving hot paths to {token.upper()}\n"
            "- Led a team of 5 engineers"
        )

        with pytest.raises(PermanentError) as exc_info:
            validate_operations(
                (
                    Reword(
                        block_id=_NO_SHORT_TOKEN_BLOCK.id, replacement_text=replacement
                    ),
                ),
                {_NO_SHORT_TOKEN_BLOCK.id: _NO_SHORT_TOKEN_BLOCK},
            )

        assert exc_info.value.details["word"] == token

    def test_a_short_token_the_source_already_has_may_be_reused(self) -> None:
        replacement = (
            "Senior Engineer at Acme\n"
            "- Moving hot paths to Go cut p99 latency\n"
            "- Led a team of 5 engineers"
        )

        validate_operations(
            (Reword(block_id=_GO_BLOCK.id, replacement_text=replacement),),
            {_GO_BLOCK.id: _GO_BLOCK},
        )

    def test_a_single_character_token_absent_from_the_source_is_rejected(self) -> None:
        """The shortest real technology tokens - `C`, `R` - are guarded too."""
        block = ContentBlock(id="block-lang", heading="SKILLS", text="Python, FastAPI")

        with pytest.raises(PermanentError) as exc_info:
            validate_operations(
                (Reword(block_id=block.id, replacement_text="Python, FastAPI, R"),),
                {block.id: block},
            )

        assert exc_info.value.details["word"] == "r"


class TestApplyOperations:
    def test_reorder_skills_reorders_the_listed_blocks(self) -> None:
        blocks = (
            ContentBlock(id="block-1", heading="SUMMARY", text="Engineer"),
            ContentBlock(id="block-2", heading="SKILLS", text="Python"),
            ContentBlock(id="block-3", heading="SKILLS", text="FastAPI"),
            ContentBlock(id="block-4", heading="SKILLS", text="PostgreSQL"),
        )
        operations = (ReorderSkills(skill_block_ids=("block-4", "block-3", "block-2")),)
        validate_operations(operations, _by_id(blocks))
        result = apply_operations(blocks, operations)
        assert [block.text for block in result] == [
            "Engineer",
            "PostgreSQL",
            "FastAPI",
            "Python",
        ]

    def test_reorder_skills_leaves_unlisted_blocks_in_place(self) -> None:
        blocks = (
            ContentBlock(id="block-1", heading="SUMMARY", text="Engineer"),
            ContentBlock(id="block-2", heading="SKILLS", text="Python"),
            ContentBlock(id="block-3", heading="SKILLS", text="FastAPI"),
        )
        operations = (ReorderSkills(skill_block_ids=("block-3", "block-2")),)
        result = apply_operations(blocks, operations)
        assert [block.text for block in result] == ["Engineer", "FastAPI", "Python"]

    def test_reorder_bullets_reorders_within_the_block(self) -> None:
        block = ContentBlock(
            id="block-1",
            heading="EXPERIENCE",
            text="Senior Engineer at Acme\n- First bullet\n- Second bullet",
        )
        operations = (
            ReorderBullets(block_id="block-1", bullet_ids=("block-1:1", "block-1:0")),
        )
        validate_operations(operations, {"block-1": block})
        result = apply_operations((block,), operations)
        assert result[0].text == (
            "Senior Engineer at Acme\n- Second bullet\n- First bullet"
        )

    def test_emphasize_project_marks_the_block_without_changing_words(self) -> None:
        block = ContentBlock(id="block-1", heading="PROJECTS", text="- RAG chatbot")
        operations = (EmphasizeProject(block_id="block-1"),)
        validate_operations(operations, {"block-1": block})
        result = apply_operations((block,), operations)
        assert result[0].emphasized is True
        assert result[0].text == block.text

    def test_reword_replaces_the_block_text_and_keeps_the_heading(self) -> None:
        operations = (
            Reword(
                block_id=_SOURCE_BLOCK.id,
                replacement_text="Senior Engineer at Acme\n- Python experience",
            ),
        )
        validate_operations(operations, {_SOURCE_BLOCK.id: _SOURCE_BLOCK})
        result = apply_operations((_SOURCE_BLOCK,), operations)
        assert result[0].heading == "EXPERIENCE"
        assert result[0].text == "Senior Engineer at Acme\n- Python experience"

    def test_apply_operations_does_not_mutate_the_source(self) -> None:
        blocks = _blocks()
        experience = _block_with_heading(blocks, "EXPERIENCE")
        operations = (
            ReorderBullets(
                block_id=experience.id,
                bullet_ids=tuple(reversed(bullet_ids(experience))),
            ),
        )
        apply_operations(blocks, operations)
        assert experience.text == (
            "Senior Engineer at Acme, where I built the billing platform.\n"
            "- Built APIs for 1000 users\n"
            "- Led a team of 5 engineers"
        )


class TestValidateClaims:
    def test_identical_text_is_valid(self) -> None:
        report = validate_claims(_CV_TEXT, _CV_TEXT)
        assert report.valid
        assert report.violations == ()

    def test_a_changed_number_is_a_violation(self) -> None:
        report = validate_claims(
            "Managed a team of 5 engineers", "Managed a team of 10 engineers"
        )
        assert not report.valid
        assert [violation.claim for violation in report.violations] == ["10"]

    def test_a_new_number_is_a_violation(self) -> None:
        report = validate_claims("Built APIs", "Built APIs for 1000 users")
        assert not report.valid
        assert [violation.claim for violation in report.violations] == ["1000"]

    def test_a_dropped_number_is_not_a_violation(self) -> None:
        """Removing a claim is safe; only inventing one is not."""
        report = validate_claims("Built APIs for 1000 users", "Built APIs")
        assert report.valid

    def test_reordering_preserves_the_claim_multiset(self) -> None:
        report = validate_claims(
            "5 years at Acme and 1000 users", "1000 users and 5 years at Acme"
        )
        assert report.valid

    def test_a_repeated_number_may_only_be_repeated_as_often(self) -> None:
        report = validate_claims("5 engineers", "5 engineers and 5 more")
        assert not report.valid
        assert [violation.claim for violation in report.violations] == ["5"]

    def test_percentages_and_money_are_claims(self) -> None:
        report = validate_claims("raised revenue by 20%", "raised revenue by 30%")
        assert not report.valid
        assert [violation.claim for violation in report.violations] == ["30%"]

    def test_the_report_carries_both_claim_multisets(self) -> None:
        report = validate_claims("5 years", "5 years and 10 months")
        assert report.source_claims == ("5",)
        assert report.tailored_claims == ("5", "10")
