"""Resume tailoring: the only operations tailoring may perform (§2.4.4).

Tailoring reorders, emphasises and rewords what the CV
already says. It never invents content: every operation
targets an existing block, and a reword may only draw on
the words and numbers the source block already contains.
That is what makes the guarantee checkable - a request to
"add Kubernetes experience" is rejected here,
deterministically, before any model output is trusted.

The block model is deliberately simple. `extract_blocks`
splits CV text into addressable blocks the same way the
rule-based section detector does - a block starts at a
short heading line and runs until the next one - so block
ids are stable across runs and a re-run of a tailoring
produces the same result.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Any, Final

from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId
from app.domain.common.text_norm import KEYWORD_NORMALIZER
from app.domain.resume.validation import validate_claims

#: A heading is a short line. The bound mirrors the rule
#: based section detector: six words is enough for every
#: real CV heading ("Professional Experience" is three)
#: and short enough to exclude prose.
_MAX_HEADING_WORDS: Final[int] = 6
_SECTION_HEADINGS: Final[frozenset[str]] = frozenset(
    {
        "summary",
        "professional summary",
        "profile",
        "professional profile",
        "objective",
        "experience",
        "professional experience",
        "work experience",
        "employment",
        "employment history",
        "skills",
        "technical skills",
        "core skills",
        "key skills",
        "competencies",
        "core competencies",
        "education",
        "academic background",
        "qualifications",
        "projects",
        "selected projects",
        "certifications",
        "certificates",
        "languages",
        "awards",
        "publications",
        "volunteering",
        "interests",
        "achievements",
        "professional development",
        "contact",
        "contact information",
    }
)

#: Lines that start a bullet. A bullet line is content,
#: never a heading, however short it is. The dashes are
#: real bullet glyphs in CVs, not punctuation.
_BULLET_MARKERS: Final[tuple[str, ...]] = (
    "-",
    "*",
    "•",
    "–",  # noqa: RUF001 - a real CV bullet glyph, not punctuation
    "—",
    "‣",
    "◦",
)


class OperationType(StrEnum):
    """The discriminator of the tailoring operation union."""

    REORDER_SKILLS = "reorder_skills"
    REORDER_BULLETS = "reorder_bullets"
    EMPHASIZE_PROJECT = "emphasize_project"
    REWORD = "reword"


@dataclass(frozen=True, slots=True, kw_only=True)
class ReorderSkills:
    """A new order for the skill blocks, by block id."""

    type: OperationType = OperationType.REORDER_SKILLS
    skill_block_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class ReorderBullets:
    """A new order for the bullets of one block, by bullet id."""

    type: OperationType = OperationType.REORDER_BULLETS
    block_id: str
    bullet_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class EmphasizeProject:
    """Mark an existing project block as emphasised."""

    type: OperationType = OperationType.EMPHASIZE_PROJECT
    block_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Reword:
    """Rewrite the wording of one existing block.

    The replacement must preserve the block's numeric
    claims and may only use words the source block
    already contains.
    """

    type: OperationType = OperationType.REWORD
    block_id: str
    replacement_text: str


#: The discriminated union of every allowed operation.
TailoringOperation = ReorderSkills | ReorderBullets | EmphasizeProject | Reword


@dataclass(frozen=True, slots=True)
class ContentBlock:
    """One addressable block of a CV.

    `heading` is the block's heading line when it has one,
    `text` is everything else. `rendered` is the block as
    it appears in the CV. `emphasized` is metadata for the
    renderer: emphasis never changes the block's words, so
    it can never change its claims.
    """

    id: str
    text: str
    heading: str | None = None
    emphasized: bool = False

    @property
    def rendered(self) -> str:
        if self.heading:
            return f"{self.heading}\n{self.text}"
        return self.text


@dataclass(frozen=True, slots=True)
class TailoringRequest:
    """A request to tailor one resume for one job description.

    `instructions` is the candidate's free text. It is
    input to the tailoring model, never content: the model
    may only return operations over the resume's own
    blocks, so a request to "add Kubernetes experience"
    can only be honoured if the source already says
    Kubernetes - which is exactly what `validate_operations`
    enforces.
    """

    candidate_id: CandidateId
    resume_id: ResumeId
    job_description: str
    instructions: str
    target_label: str | None = None


@dataclass(frozen=True, slots=True)
class ResumeVersionRecord:
    """One recorded tailoring version (§2.4.8).

    A tailored resume is reconstructable from its row:
    the parent version, the operation list, the prompt
    version that produced it and the validation result
    that gated it.
    """

    id: str
    candidate_id: CandidateId
    resume_id: ResumeId
    version_number: int
    tailored_text: str
    operations: tuple[TailoringOperation, ...]
    prompt_version: str
    validation_report: dict[str, Any]
    parent_version_id: str | None = None
    tailoring_rationale: str | None = None
    is_ats_safe: bool = True
    pdf_object_id: str | None = None
    created_at: datetime | None = None


def extract_blocks(text: str) -> tuple[ContentBlock, ...]:
    """Split CV text into addressable blocks.

    Rule-based, mirroring the section detector: a block
    starts at a heading line - short, no sentence-ending
    punctuation, not a bullet, not an email - and runs
    until the next heading. Text before the first heading
    is the first block. Every line of the source survives
    in exactly one block, so no claim can be lost or
    gained by the split itself.
    """
    blocks: list[ContentBlock] = []
    heading: str | None = None
    body: list[str] = []
    for line in (text or "").splitlines():
        if _is_heading(line) and (body or heading is not None):
            _append_block(blocks, heading, body)
            heading = line.strip()
            body = []
        elif _is_heading(line):
            heading = line.strip()
        else:
            body.append(line)
    _append_block(blocks, heading, body)
    return tuple(blocks)


def bullet_ids(block: ContentBlock) -> tuple[str, ...]:
    """The ids of a block's bullet lines, in order.

    A bullet's id is its ordinal among the block's
    bullets, so the ids stay meaningful even when the
    prose around them changes.
    """
    return tuple(
        f"{block.id}:{index}"
        for index, _line in enumerate(
            line for line in block.text.splitlines() if _is_bullet_line(line)
        )
    )


def validate_operations(
    operations: tuple[TailoringOperation, ...],
    valid_block_ids: Mapping[str, ContentBlock],
) -> None:
    """Validate an operation list against the source blocks.

    `valid_block_ids` maps every addressable block id to
    its block: the keys are the ids an operation may
    reference, and the values are what a reword may draw
    on. Raises `PermanentError` with details on the first
    violation; a list that passes here is safe to apply.
    """
    for operation in operations:
        _validate_operation(operation, valid_block_ids)


def apply_operations(
    blocks: tuple[ContentBlock, ...],
    operations: tuple[TailoringOperation, ...],
) -> tuple[ContentBlock, ...]:
    """Apply a validated operation list, purely.

    The source blocks are never mutated: every operation
    produces new block objects, and the returned sequence
    contains only blocks derived from the source.
    """
    result = list(blocks)
    for operation in operations:
        if isinstance(operation, ReorderSkills):
            result = _apply_reorder_skills(result, operation)
        elif isinstance(operation, ReorderBullets):
            result = [
                _apply_reorder_bullets(block, operation)
                if block.id == operation.block_id
                else block
                for block in result
            ]
        elif isinstance(operation, EmphasizeProject):
            result = [
                replace(block, emphasized=True) if block.id == operation.block_id else block
                for block in result
            ]
        else:
            result = [
                replace(block, text=operation.replacement_text)
                if block.id == operation.block_id
                else block
                for block in result
            ]
    return tuple(result)


def operation_to_dict(operation: TailoringOperation) -> dict[str, Any]:
    """An operation as a JSON-safe dict, discriminator included."""
    if isinstance(operation, ReorderSkills):
        return {
            "type": operation.type.value,
            "skill_block_ids": list(operation.skill_block_ids),
        }
    if isinstance(operation, ReorderBullets):
        return {
            "type": operation.type.value,
            "block_id": operation.block_id,
            "bullet_ids": list(operation.bullet_ids),
        }
    if isinstance(operation, EmphasizeProject):
        return {"type": operation.type.value, "block_id": operation.block_id}
    return {
        "type": operation.type.value,
        "block_id": operation.block_id,
        "replacement_text": operation.replacement_text,
    }


def operation_from_dict(data: dict[str, Any]) -> TailoringOperation:
    """Rebuild an operation from its persisted dict."""
    operation_type = OperationType(str(data["type"]))
    if operation_type is OperationType.REORDER_SKILLS:
        return ReorderSkills(
            skill_block_ids=tuple(str(block_id) for block_id in data["skill_block_ids"])
        )
    if operation_type is OperationType.REORDER_BULLETS:
        return ReorderBullets(
            block_id=str(data["block_id"]),
            bullet_ids=tuple(str(bullet_id) for bullet_id in data["bullet_ids"]),
        )
    if operation_type is OperationType.EMPHASIZE_PROJECT:
        return EmphasizeProject(block_id=str(data["block_id"]))
    return Reword(
        block_id=str(data["block_id"]),
        replacement_text=str(data["replacement_text"]),
    )


def operations_to_dicts(
    operations: tuple[TailoringOperation, ...],
) -> list[dict[str, Any]]:
    """An operation list as a JSON-safe list of dicts."""
    return [operation_to_dict(operation) for operation in operations]


def operations_from_dicts(
    data: list[dict[str, Any]] | None,
) -> tuple[TailoringOperation, ...]:
    """Rebuild an operation list from its persisted form."""
    return tuple(operation_from_dict(item) for item in data or ())


def _append_block(blocks: list[ContentBlock], heading: str | None, body: list[str]) -> None:
    text = "\n".join(body).strip()
    if not text and not heading:
        return
    blocks.append(ContentBlock(id=f"block-{len(blocks) + 1}", text=text, heading=heading))


def _is_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped or "@" in stripped or _is_bullet_line(line):
        return False
    if stripped[-1] in ".!?":
        return False
    label = " ".join(stripped.casefold().rstrip(":").split())
    return len(stripped.split()) <= _MAX_HEADING_WORDS and label in _SECTION_HEADINGS


def _is_bullet_line(line: str) -> bool:
    stripped = line.strip()
    return len(stripped) > 1 and stripped[0] in _BULLET_MARKERS


def _validate_operation(
    operation: TailoringOperation,
    valid_block_ids: Mapping[str, ContentBlock],
) -> None:
    if isinstance(operation, ReorderSkills):
        _validate_reorder_skills(operation, valid_block_ids)
    elif isinstance(operation, ReorderBullets):
        _validate_reorder_bullets(operation, valid_block_ids)
    elif isinstance(operation, EmphasizeProject):
        _require_known_block(operation.block_id, valid_block_ids)
    else:
        _validate_reword(operation, valid_block_ids)


def _require_known_block(
    block_id: str, valid_block_ids: Mapping[str, ContentBlock]
) -> ContentBlock:
    block = valid_block_ids.get(block_id)
    if block is None:
        raise PermanentError(
            "the operation references a block the resume does not have",
            details={"block_id": block_id},
        )
    return block


def _validate_reorder_skills(
    operation: ReorderSkills,
    valid_block_ids: Mapping[str, ContentBlock],
) -> None:
    for block_id in operation.skill_block_ids:
        block = _require_known_block(block_id, valid_block_ids)
        if block.heading is None or "skill" not in block.heading.casefold():
            raise PermanentError(
                "a reorder-skills operation may only target a skills section",
                details={"block_id": block_id},
            )
    if len(set(operation.skill_block_ids)) != len(operation.skill_block_ids):
        raise PermanentError(
            "a reorder-skills operation lists a block more than once",
            details={"skill_block_ids": list(operation.skill_block_ids)},
        )


def _validate_reorder_bullets(
    operation: ReorderBullets,
    valid_block_ids: Mapping[str, ContentBlock],
) -> None:
    block = _require_known_block(operation.block_id, valid_block_ids)
    expected = bullet_ids(block)
    if sorted(operation.bullet_ids) != sorted(expected):
        raise PermanentError(
            "a reorder-bullets operation must list the block's bullets exactly once",
            details={
                "block_id": operation.block_id,
                "bullet_ids": list(operation.bullet_ids),
                "expected_bullet_ids": list(expected),
            },
        )


def _validate_reword(
    operation: Reword,
    valid_block_ids: Mapping[str, ContentBlock],
) -> None:
    block = _require_known_block(operation.block_id, valid_block_ids)
    if not operation.replacement_text.strip():
        raise PermanentError(
            "a reword operation needs replacement text",
            details={"block_id": operation.block_id},
        )
    source_text = "\n".join(part for part in (block.heading, block.text) if part)
    report = validate_claims(source_text, operation.replacement_text)
    if not report.valid:
        raise PermanentError(
            "a reword operation changed a numeric claim",
            details={
                "block_id": operation.block_id,
                "violations": [violation.claim for violation in report.violations],
            },
        )
    _reject_new_content(operation.replacement_text, source_text)


def _reject_new_content(replacement: str, source_text: str) -> None:
    """Refuse wording the source block does not already contain.

    Rewriting is a recombination of the CV's own words, so
    every significant token of the replacement must occur
    in the source block. This is what rejects "add
    Kubernetes experience" when the CV never says
    Kubernetes: the token has nowhere to come from.
    """
    source_tokens = _content_tokens(source_text)
    for token in _content_tokens(replacement):
        if token not in source_tokens:
            raise PermanentError(
                "a reword operation introduces content absent from the source block",
                details={"word": token},
            )


def _content_tokens(text: str) -> frozenset[str]:
    """Every token of a text, the short ones included.

    A token of one or two characters is not noise: `Go`,
    `AI`, `ML`, `UX`, `QA`, `CI` and `CD` are exactly the
    technologies a reword could try to introduce, and
    dropping short tokens let them pass as though the
    source had said them. Numeric claims stay guarded by
    `validate_claims`, which compares them as multisets.
    """
    return frozenset(KEYWORD_NORMALIZER.tokens(text))


def _apply_reorder_skills(
    blocks: list[ContentBlock], operation: ReorderSkills
) -> list[ContentBlock]:
    listed = set(operation.skill_block_ids)
    positions = [index for index, block in enumerate(blocks) if block.id in listed]
    by_id = {block.id: block for block in blocks}
    replacements = [by_id[block_id] for block_id in operation.skill_block_ids]
    result = list(blocks)
    # The positions the listed blocks occupied keep their
    # occupants, in the new order; every other block stays
    # exactly where it was.
    for position, block in zip(positions, replacements, strict=True):
        result[position] = block
    return result


def _apply_reorder_bullets(block: ContentBlock, operation: ReorderBullets) -> ContentBlock:
    lines = block.text.splitlines()
    by_id = {
        f"{block.id}:{index}": line
        for index, line in enumerate(line for line in lines if _is_bullet_line(line))
    }
    ordered = [by_id[bullet_id] for bullet_id in operation.bullet_ids]
    rebuilt: list[str] = []
    cursor = 0
    for line in lines:
        if _is_bullet_line(line):
            rebuilt.append(ordered[cursor])
            cursor += 1
        else:
            rebuilt.append(line)
    return replace(block, text="\n".join(rebuilt))


__all__ = [
    "ContentBlock",
    "EmphasizeProject",
    "OperationType",
    "ReorderBullets",
    "ReorderSkills",
    "ResumeVersionRecord",
    "Reword",
    "TailoringOperation",
    "TailoringRequest",
    "apply_operations",
    "bullet_ids",
    "extract_blocks",
    "operation_from_dict",
    "operation_to_dict",
    "operations_from_dicts",
    "operations_to_dicts",
    "validate_operations",
]
