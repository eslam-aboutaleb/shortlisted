"""The deployment source catalog: every advertised provider, honestly labelled.

Issue #26: `SourcesSettings` advertises optional Adzuna/USAJobs credentials and
Google CSE fields, and the FX enum advertises providers `build_fx_provider`
cannot build. The catalog is the typed answer: one descriptor per advertised
provider, its support coming from the adapter factories this tree actually
ships, never from the mere presence of a settings field.
"""

from __future__ import annotations

import pytest

from app.config.settings import Settings
from app.infrastructure.composition import build_configured_sources
from app.infrastructure.sources.catalog import (
    CatalogStatus,
    build_source_catalog,
)

pytestmark = pytest.mark.unit

#: The model roles `LLMSettings` requires before any `Settings` can be built.
MODEL_ROLES = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

#: Every provider the settings tree advertises, implemented or not.
ADVERTISED = {
    "greenhouse",
    "ashby",
    "lever",
    "bamboohr",
    "teamtailor",
    "recruitee",
    "breezy",
    "personio",
    "smartrecruiters",
    "remotive",
    "arbeitnow",
    "remoteok",
    "himalayas",
    "weworkremotely",
    "wuzzuf",
    "bayt",
    "serpapi_google_jobs",
    "mcp",
    "linkedin",
    "adzuna",
    "usajobs",
    "google_cse",
}

#: The providers this tree ships adapters for. Everything else in ADVERTISED
#: must be explicitly unsupported, never silently absent.
IMPLEMENTED = {
    "greenhouse",
    "ashby",
    "lever",
    "bamboohr",
    "teamtailor",
    "recruitee",
    "breezy",
    "personio",
    "smartrecruiters",
    "remotive",
    "arbeitnow",
    "remoteok",
    "himalayas",
    "weworkremotely",
    "wuzzuf",
    "bayt",
    "serpapi_google_jobs",
    "mcp",
    "linkedin",
}


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, llm={"models": MODEL_ROLES}, **overrides)


def _catalog(settings: Settings):
    return {d.provider_id: d for d in build_source_catalog(settings)}


def test_every_advertised_provider_has_a_descriptor() -> None:
    catalog = _catalog(_settings())
    assert set(catalog) == ADVERTISED


def test_every_descriptor_is_implemented_or_explicitly_unsupported() -> None:
    catalog = _catalog(_settings())
    for provider_id, descriptor in catalog.items():
        if descriptor.implemented:
            assert provider_id in IMPLEMENTED, provider_id
            continue
        # An unimplemented provider is a deliberate state, never a silent gap:
        # the descriptor says so and can never report configured.
        assert descriptor.status in {
            CatalogStatus.COMING_SOON,
            CatalogStatus.REJECTED_BY_COMPLIANCE,
        }, provider_id
        assert not descriptor.configured, provider_id
    assert {p for p, d in catalog.items() if d.implemented} == IMPLEMENTED


def test_settings_fields_alone_do_not_generate_a_configured_descriptor() -> None:
    """Adzuna/USAJobs/CSE credential strings are inert: no adapter reads them."""
    settings = _settings(
        sources={
            "adzuna": {"adzuna_app_id": "id", "adzuna_app_key": "key"},
            "usajobs": {"usajobs_api_key": "key", "usajobs_email": "ops@example.com"},
        },
        discovery={
            "web_search_enabled": True,
            "google_cse_api_key": "key",
            "google_cse_cx": "cx",
            "serpapi_api_key": "serp-key",
        },
    )
    catalog = _catalog(settings)
    for provider_id in ("adzuna", "usajobs", "google_cse"):
        descriptor = catalog[provider_id]
        assert not descriptor.implemented, provider_id
        assert not descriptor.configured, provider_id
        assert descriptor.status is not CatalogStatus.CONFIGURED, provider_id
    # And no source is built for them either.
    names = {source.name for source in build_configured_sources(settings)}
    assert "adzuna" not in names
    assert "usajobs" not in names
    assert "google_cse" not in names
    # The implemented web-search provider does configure from its real key.
    assert catalog["serpapi_google_jobs"].configured
    assert catalog["serpapi_google_jobs"].status is CatalogStatus.CONFIGURED


FREE_FEEDS = {
    "remotive",
    "arbeitnow",
    "remoteok",
    "himalayas",
    "weworkremotely",
    "wuzzuf",
    "bayt",
}


def test_empty_deployment_configures_only_the_free_feeds() -> None:
    catalog = _catalog(_settings())
    configured = {p for p, d in catalog.items() if d.configured}
    assert configured == FREE_FEEDS
    for provider_id in IMPLEMENTED - FREE_FEEDS:
        descriptor = catalog[provider_id]
        if descriptor.compliance_allowed:
            assert descriptor.status is CatalogStatus.REQUIRES_SERVER_ADMIN, provider_id


def test_board_lists_and_switches_configure_their_providers() -> None:
    settings = _settings(
        sources={
            "greenhouse": {"boards": ["acme", "beta"]},
            "ashby": {"boards": ["acme"]},
            "lever": {"companies": ["acme"]},
            "bamboohr": {"tenants": ["acme"]},
            "teamtailor": {"boards": ["acme"]},
            "recruitee": {"boards": ["acme"]},
            "breezy": {"boards": ["acme"]},
            "personio": {"boards": ["acme"]},
            "smartrecruiters": {"boards": ["Acme"]},
            "remotive": {"enabled": True},
            "arbeitnow": {"enabled": True},
            "remoteok": {"enabled": True},
            "mcp": {"enabled": True, "endpoint": "http://127.0.0.1:9000/mcp"},
            "linkedin": {"email": "ops@example.com", "password": "secret"},
        }
    )
    catalog = _catalog(settings)
    assert catalog["greenhouse"].status is CatalogStatus.CONFIGURED
    assert catalog["greenhouse"].board_count == 2
    for provider_id in (
        "ashby",
        "lever",
        "bamboohr",
        "teamtailor",
        "recruitee",
        "breezy",
        "personio",
        "smartrecruiters",
        "remotive",
        "arbeitnow",
        "remoteok",
        "mcp",
        "linkedin",
    ):
        assert catalog[provider_id].configured, provider_id
        assert catalog[provider_id].status is CatalogStatus.CONFIGURED, provider_id


def test_compliance_refusal_wins_over_configuration() -> None:
    """A provider off the allow-list is rejected even when fully configured."""
    settings = _settings(
        sources={"remotive": {"enabled": True}},
        compliance={
            "allowed_sources": tuple(
                name for name in _settings().compliance.allowed_sources if name != "remotive"
            )
        },
    )
    descriptor = _catalog(settings)["remotive"]
    assert descriptor.configured
    assert not descriptor.compliance_allowed
    assert descriptor.status is CatalogStatus.REJECTED_BY_COMPLIANCE


def test_unimplemented_providers_not_on_the_allowlist_are_rejected() -> None:
    catalog = _catalog(_settings())
    for provider_id in ("adzuna", "usajobs", "google_cse"):
        assert catalog[provider_id].status is CatalogStatus.REJECTED_BY_COMPLIANCE, provider_id


def test_unimplemented_providers_on_the_allowlist_are_coming_soon() -> None:
    settings = _settings(
        compliance={"allowed_sources": ("adzuna",)},
    )
    descriptor = _catalog(settings)["adzuna"]
    assert descriptor.compliance_allowed
    assert descriptor.status is CatalogStatus.COMING_SOON


def test_descriptors_carry_their_config_schema_and_capabilities() -> None:
    catalog = _catalog(_settings())
    greenhouse = catalog["greenhouse"]
    assert "APP_SOURCES__GREENHOUSE__BOARDS" in greenhouse.config_fields
    assert greenhouse.supports_search
    adzuna = catalog["adzuna"]
    assert "APP_SOURCES__ADZUNA__APP_ID" in adzuna.config_fields
    assert adzuna.detail  # says why it cannot be used, never blank
