"""FX configuration honesty (#26): no provider is claimed without an adapter."""

from __future__ import annotations

import pytest

from app.config.settings import Settings
from app.infrastructure.composition import build_fx_provider, fx_provider_status

pytestmark = pytest.mark.unit

ROLES = {
    "extraction": "t/e",
    "classification": "t/c",
    "embeddings": "t/m",
    "job_matching": "t/j",
    "answer_generation": "t/a",
    "validation": "t/v",
}


def _settings(**fx: object) -> Settings:
    return Settings(_env_file=None, llm={"models": ROLES}, fx=fx)


def test_off_by_default_makes_no_provider() -> None:
    settings = _settings()
    assert fx_provider_status(settings)[0] == "disabled"
    assert build_fx_provider(settings) is None


def test_frankfurter_is_the_only_active_provider() -> None:
    settings = _settings(enabled=True, default_provider="frankfurter")
    assert fx_provider_status(settings) == ("active", None)
    assert build_fx_provider(settings) is not None


@pytest.mark.parametrize("name", ["exchangeratehost", "openexchangerates", "manual"])
def test_unsupported_providers_are_unavailable_even_with_credentials(name: str) -> None:
    settings = _settings(
        enabled=True,
        default_provider=name,
        openexchangerates_app_id="id",
        exchangeratehost_access_key="key",
        manual_rates_json='{"EUR": 1.1}',
    )
    status, reason = fx_provider_status(settings)
    assert status == "unsupported"
    assert reason and "FX_UNAVAILABLE" in reason
    # No provider, so no rate: the salary policy answers SALARY_UNKNOWN.
    assert build_fx_provider(settings) is None
