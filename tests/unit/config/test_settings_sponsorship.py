"""The sponsorship-signal deployment switch (plan 29).

The stage reads a text field the pipeline already holds, so the default
is on and costs nothing: it is inert under the default `ignore` policy.
Turning it off is the deployment-level rollback, and it must be exactly
as inert — the switch is the whole feature, not one of two ways to reach
it.
"""

from __future__ import annotations

import pytest

from app.config.settings import load_settings

pytestmark = pytest.mark.unit

LLM_MODELS = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}


def build(**overrides: object) -> object:
    base: dict[str, object] = {"_env_file": None, "llm": {"models": LLM_MODELS}}
    base.update(overrides)
    return load_settings(**base)  # type: ignore[arg-type]


def test_the_stage_is_on_by_default() -> None:
    assert build().discovery.sponsorship_signals_enabled is True


def test_the_stage_can_be_switched_off() -> None:
    settings = build(discovery={"sponsorship_signals_enabled": False})
    assert settings.discovery.sponsorship_signals_enabled is False


def test_the_switch_leaves_the_rest_of_discovery_alone() -> None:
    settings = build(discovery={"sponsorship_signals_enabled": False})
    assert settings.discovery.liveness_enabled is True
    assert settings.discovery.max_applications_per_run == 25
