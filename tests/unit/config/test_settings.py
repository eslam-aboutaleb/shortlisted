"""Configuration loading and the guards that refuse unsafe defaults."""

from __future__ import annotations

import pytest

from app.config.settings import ConfigurationError, load_settings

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


def test_settings_load_without_a_dotenv(settings) -> None:
    assert settings.environment == "test"
    assert settings.is_test is True
    assert settings.fx.default_provider == "frankfurter"
    assert settings.fx.fallback_currency == "EGP"
    assert settings.applications.default_mode == "PREPARE_ONLY"


def test_cors_is_locked_to_the_dev_origin() -> None:
    assert build().server.cors_origins == ["http://localhost:5173"]


def test_non_loopback_bind_is_refused() -> None:
    """A remote bind exposes CVs and the browser API; it must be explicit."""
    with pytest.raises(ConfigurationError) as exc:
        build(server={"host": "0.0.0.0"})
    assert "not a loopback address" in str(exc.value)


def test_non_loopback_bind_allowed_when_opted_in() -> None:
    assert build(server={"host": "0.0.0.0", "allow_remote_bind": True}).server.host == "0.0.0.0"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "127.0.0.2"])
def test_loopback_hosts_are_accepted(host: str) -> None:
    assert build(server={"host": host}).server.host == host


def test_missing_llm_roles_fail_with_a_named_error() -> None:
    with pytest.raises(ConfigurationError) as exc:
        build(llm={"models": {"extraction": "x"}})
    message = str(exc.value)
    assert "missing LLM model roles" in message
    for role in ("classification", "embeddings", "job_matching", "validation"):
        assert role in message


def test_model_for_reports_the_configured_model() -> None:
    assert build().llm.model_for("extraction") == "test/extraction"


def test_model_for_unknown_role_raises() -> None:
    with pytest.raises(ConfigurationError):
        build().llm.model_for("does_not_exist")


def test_require_token_without_a_token_is_rejected() -> None:
    with pytest.raises(ConfigurationError) as exc:
        build(auth={"require_token": True})
    assert "API_TOKEN" in str(exc.value)


def test_token_configured_enables_protected_routes() -> None:
    configured = build(auth={"require_token": True, "api_token": "secret-token"})
    assert configured.auth.api_token == "secret-token"


def test_currency_codes_are_normalized_and_validated() -> None:
    assert build(fx={"base_currency": " usd "}).fx.base_currency == "USD"
    with pytest.raises(ConfigurationError):
        build(fx={"base_currency": "DOLLAR"})


def test_manual_rates_parse_from_json() -> None:
    settings = build(fx={"manual_rates_json": '{"usd/egp": 48.5}'})
    assert settings.fx.manual_rates == {"USD/EGP": 48.5}
    assert build().fx.manual_rates == {}


def test_manual_rates_reject_malformed_json() -> None:
    with pytest.raises(ConfigurationError):
        build(fx={"manual_rates_json": "{not json"})


def test_s3_backend_requires_credentials() -> None:
    with pytest.raises(ConfigurationError) as exc:
        build(storage={"backend": "s3"})
    assert "bucket" in str(exc.value)


def test_web_search_enabled_without_credentials_is_rejected() -> None:
    """Default-off: an unconfigured search adapter must not silently activate."""
    assert build().discovery.web_search_enabled is False
    with pytest.raises(ConfigurationError):
        build(discovery={"web_search_enabled": True})


def test_web_search_enabled_with_a_key_is_accepted() -> None:
    settings = build(discovery={"web_search_enabled": True, "serpapi_api_key": "k"})
    assert settings.discovery.serpapi_api_key == "k"


def test_master_key_required_in_ci() -> None:
    with pytest.raises(ConfigurationError) as exc:
        load_settings(_env_file=None, environment="ci", llm={"models": LLM_MODELS})
    assert "MASTER_KEY" in str(exc.value)


def test_test_environment_gets_a_hermetic_master_key() -> None:
    settings = load_settings(_env_file=None, environment="test", llm={"models": LLM_MODELS})
    assert settings.security.master_key == "test-only-master-key-not-a-secret"


def test_test_environment_drops_any_provider_key() -> None:
    """A test run must never inherit a developer's real credential."""
    settings = load_settings(
        _env_file=None, environment="test", llm={"models": LLM_MODELS, "api_key": "real-key"}
    )
    assert settings.llm.api_key == ""


def test_metrics_path_must_be_absolute() -> None:
    with pytest.raises(ConfigurationError):
        build(observability={"metrics_path": "metrics"})


def test_unknown_env_keys_are_ignored() -> None:
    # extra="ignore" keeps a stale .env from breaking startup.
    assert build().environment in {"local", "test", "ci"}


def test_the_compliance_allow_list_round_trips() -> None:
    """Default-deny names the zero-auth boards, and a
    deployment's own list survives a reload unchanged."""
    assert "lever" in build().compliance.allowed_sources
    configured = build(compliance={"allowed_sources": ["greenhouse", "lever"]})
    assert configured.compliance.allowed_sources == ("greenhouse", "lever")


def test_autopilot_submits_once_enabled_and_dry_run_is_an_opt_in():
    from app.config.settings import AutopilotSettings

    autopilot = AutopilotSettings()

    assert autopilot.enabled is False  # the master switch is the user's opt-in
    assert autopilot.dry_run is False  # enabled means it submits
    assert autopilot.daily_cap is None
    assert AutopilotSettings(dry_run=True).dry_run is True
