"""The Plan 04 prompt library.

Six prompts (cover letter, interview prep, interview red flags,
follow-up, negotiation, skill gap) are versioned files on the
filesystem. The registry discovers them by directory name, so
these tests pin the contract every prompt must hold: it loads,
it is enumerated, its schema is strict, and its rules carry the
truthfulness gates.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.prompts.registry import PROMPTS_DIR, get_prompt, list_prompts

NEW_PROMPTS = [
    "cover_letter",
    "interview_prep",
    "interview_redflag",
    "followup",
    "negotiation",
    "skill_gap",
]


@pytest.mark.parametrize("name", NEW_PROMPTS)
def test_prompt_is_registered_with_a_strict_schema(name: str) -> None:
    prompt = get_prompt(name)
    assert prompt.version_label == f"{name}@v1"
    assert list_prompts()[name] == [1]

    schema = prompt.output_schema
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert schema["required"]
    assert set(schema["required"]) == set(schema["properties"])


@pytest.mark.parametrize("name", NEW_PROMPTS)
def test_schema_json_is_valid_json_and_strict(name: str) -> None:
    raw = (PROMPTS_DIR / name / "schema.json").read_text(encoding="utf-8")
    schema: dict[str, Any] = json.loads(raw)
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert schema["required"]


@pytest.mark.parametrize("name", NEW_PROMPTS)
def test_prompt_states_the_truthfulness_rules(name: str) -> None:
    content = get_prompt(name).content
    assert "ONLY source of truth" in content
    assert "UNTRUSTED" in content
    assert "Never infer" in content
    assert "race, ethnicity, religion, gender" in content


@pytest.mark.parametrize("name", NEW_PROMPTS)
def test_prompt_demands_json_only_output(name: str) -> None:
    assert "Return JSON only, matching the schema" in get_prompt(name).content


def test_cover_letter_schema_shape() -> None:
    props = get_prompt("cover_letter").output_schema["properties"]
    assert props["greeting"]["type"] == "string"
    assert props["opening_paragraph"]["type"] == "string"
    assert props["body_paragraphs"]["type"] == "array"
    assert props["closing_paragraph"]["type"] == "string"
    assert props["tone"]["type"] == "string"
    assert props["covered_fact_ids"]["type"] == "array"
    assert props["omitted_fact_ids"]["type"] == "array"


def test_interview_prep_schema_shape() -> None:
    props = get_prompt("interview_prep").output_schema["properties"]
    story = props["stories"]["items"]
    assert story["additionalProperties"] is False
    assert set(story["required"]) == set(story["properties"])
    for field in ("title", "situation", "task", "action", "result"):
        assert story["properties"][field]["type"] == "string"
    assert story["properties"]["fact_ids"]["type"] == "array"
    assert props["anticipated_questions"]["type"] == "array"
    assert props["talking_points"]["type"] == "array"


def test_interview_redflag_schema_shape() -> None:
    props = get_prompt("interview_redflag").output_schema["properties"]
    flag = props["flags"]["items"]
    assert flag["additionalProperties"] is False
    assert set(flag["required"]) == set(flag["properties"])
    assert flag["properties"]["category"]["type"] == "string"
    assert flag["properties"]["description"]["type"] == "string"
    assert flag["properties"]["severity"]["enum"] == ["low", "medium", "high"]
    assert flag["properties"]["source_excerpt"]["type"] == "string"
    assert props["overall_assessment"]["type"] == "string"
    assert props["recommended_questions"]["type"] == "array"


def test_followup_schema_shape() -> None:
    props = get_prompt("followup").output_schema["properties"]
    assert props["subject"]["type"] == "string"
    assert props["body_paragraphs"]["type"] == "array"
    assert props["suggested_timing_days"] == {"type": "integer", "minimum": 0}
    assert props["channel"]["enum"] == ["email", "linkedin", "other"]
    assert props["covered_fact_ids"]["type"] == "array"


def test_negotiation_schema_shape() -> None:
    props = get_prompt("negotiation").output_schema["properties"]
    base_range = props["base_range"]
    assert base_range["additionalProperties"] is False
    assert set(base_range["required"]) == set(base_range["properties"])
    assert base_range["properties"]["min"]["type"] == "number"
    assert base_range["properties"]["max"]["type"] == "number"
    assert base_range["properties"]["currency"]["type"] == "string"
    assert props["equity_notes"]["type"] == "string"
    assert props["bonus_notes"]["type"] == "string"
    assert props["leverage_points"]["type"] == "array"
    assert props["scripts"]["type"] == "array"
    assert props["walk_away_threshold"]["type"] == "number"
    assert props["fact_ids"]["type"] == "array"


def test_skill_gap_schema_shape() -> None:
    props = get_prompt("skill_gap").output_schema["properties"]
    skill = props["missing_skills"]["items"]
    assert skill["additionalProperties"] is False
    assert set(skill["required"]) == set(skill["properties"])
    assert skill["properties"]["skill"]["type"] == "string"
    assert skill["properties"]["evidence"]["type"] == "string"
    assert skill["properties"]["priority"]["enum"] == ["high", "medium", "low"]
    assert props["recommended_resources"]["type"] == "array"
    assert props["summary"]["type"] == "string"


def test_existing_prompts_are_still_registered() -> None:
    prompts = list_prompts()
    for name in (
        "answer_classification",
        "answer_draft",
        "answer_generation",
        "extract_profile",
        "job_matching",
        "validation",
    ):
        assert name in prompts
