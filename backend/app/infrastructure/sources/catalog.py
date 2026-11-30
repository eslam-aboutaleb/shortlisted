"""The deployment's source catalog: every advertised provider, honestly labelled.

`build_configured_sources` answers "what did this deployment configure?" This
module answers the wider question a first-run screen needs: "what could it
configure, and what is only advertised?" Every provider the settings tree
names gets one descriptor, and the descriptor's support comes from the adapter
factories this tree actually ships — never from the mere presence of a
settings field. An Adzuna credential string is inert configuration, so the
Adzuna descriptor says `COMING_SOON` (or `REJECTED_BY_COMPLIANCE` off the
allow-list), and it can never report `configured`.

The status precedence is deliberate: a compliance refusal is named first,
because a provider the allow-list denies is unavailable however much config it
carries; then implementation, because config for an unbuilt adapter is inert;
then configuration; and what remains is an implemented provider waiting on the
operator — `REQUIRES_SERVER_ADMIN`, the only state a candidate cannot fix.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.config.settings import Settings
from app.infrastructure.composition import linkedin_credentials


class CatalogStatus(StrEnum):
    """Where a provider stands, in words a setup screen can act on."""

    #: The deployment supplied what the adapter needs; a candidate can enable it.
    CONFIGURED = "configured"
    #: Implemented here, but only the operator can supply what it needs.
    REQUIRES_SERVER_ADMIN = "requires_server_admin"
    #: Advertised in settings, but this tree ships no adapter for it.
    COMING_SOON = "coming_soon"
    #: The compliance allow-list denies it, whatever the config says.
    REJECTED_BY_COMPLIANCE = "rejected_by_compliance"


@dataclass(frozen=True, slots=True)
class ProviderDescriptor:
    """One advertised provider's honest state.

    `configured` is derived from the same settings reads
    `build_configured_sources` makes, so a descriptor says CONFIGURED exactly
    when composition would build the source. `config_fields` names the
    environment variables an operator needs; `board_count` lets a multi-board
    kind say "Greenhouse, 3 boards" without leaking the tokens.
    """

    provider_id: str
    label: str
    kind: str
    transport: str
    implemented: bool
    compliance_allowed: bool
    configured: bool
    board_count: int
    supports_search: bool
    supports_inspect: bool
    supports_application: bool
    supports_filters: bool
    requires_credentials: bool
    requires_boards: bool
    config_fields: tuple[str, ...]
    status: CatalogStatus
    detail: str | None = None


def _status(*, implemented: bool, allowed: bool, configured: bool) -> CatalogStatus:
    if not allowed:
        return CatalogStatus.REJECTED_BY_COMPLIANCE
    if not implemented:
        return CatalogStatus.COMING_SOON
    if configured:
        return CatalogStatus.CONFIGURED
    return CatalogStatus.REQUIRES_SERVER_ADMIN


def _board_kind(
    settings: Settings,
    *,
    provider_id: str,
    label: str,
    boards: tuple[str, ...],
    env_var: str,
    credentials: bool = False,
) -> ProviderDescriptor:
    allowed = provider_id in settings.compliance.allowed_sources
    configured = bool(boards)
    return ProviderDescriptor(
        provider_id=provider_id,
        label=label,
        kind="ats_board",
        transport="http",
        implemented=True,
        compliance_allowed=allowed,
        configured=configured,
        board_count=len(boards),
        supports_search=True,
        supports_inspect=True,
        supports_application=True,
        supports_filters=False,
        requires_credentials=credentials,
        requires_boards=True,
        config_fields=(env_var,),
        status=_status(implemented=True, allowed=allowed, configured=configured),
        detail=None if configured else f"the operator names boards in {env_var}",
    )


def _feed_kind(
    settings: Settings,
    *,
    provider_id: str,
    label: str,
    enabled: bool,
    env_var: str,
    experimental: bool = False,
) -> ProviderDescriptor:
    allowed = provider_id in settings.compliance.allowed_sources
    return ProviderDescriptor(
        provider_id=provider_id,
        label=label,
        kind="aggregator_feed",
        transport="http",
        implemented=True,
        compliance_allowed=allowed,
        configured=enabled,
        board_count=0,
        supports_search=True,
        supports_inspect=True,
        supports_application=False,
        supports_filters=False,
        requires_credentials=False,
        requires_boards=False,
        config_fields=(env_var,),
        status=_status(implemented=True, allowed=allowed, configured=enabled),
        detail=(None if enabled else f"the operator switches it on with {env_var}=true")
        if not experimental
        else "experimental, unofficial source: it may break, and a break is reported "
        "as a failed source with its reason"
        + ("" if enabled else f"; switched off, set {env_var}=true to enable it"),
    )


def _unimplemented(
    settings: Settings,
    *,
    provider_id: str,
    label: str,
    kind: str,
    env_vars: tuple[str, ...],
    requires_credentials: bool = True,
) -> ProviderDescriptor:
    allowed = provider_id in settings.compliance.allowed_sources
    status = _status(implemented=False, allowed=allowed, configured=False)
    detail = (
        "the compliance allow-list does not permit it"
        if status is CatalogStatus.REJECTED_BY_COMPLIANCE
        else "advertised in settings, but this build ships no adapter for it; "
        "the credentials are inert until one lands"
    )
    return ProviderDescriptor(
        provider_id=provider_id,
        label=label,
        kind=kind,
        transport="http",
        implemented=False,
        compliance_allowed=allowed,
        configured=False,
        board_count=0,
        supports_search=False,
        supports_inspect=False,
        supports_application=False,
        supports_filters=False,
        requires_credentials=requires_credentials,
        requires_boards=False,
        config_fields=env_vars,
        status=status,
        detail=detail,
    )


def build_source_catalog(settings: Settings) -> tuple[ProviderDescriptor, ...]:
    """One descriptor per advertised provider, support from real factories.

    The configured reads mirror `build_configured_sources` exactly: a
    descriptor is CONFIGURED precisely when composition would build the
    source, so the catalog and the runtime can never disagree about what is
    set up.
    """
    sources = settings.sources
    discovery = settings.discovery
    descriptors: list[ProviderDescriptor] = [
        _board_kind(
            settings,
            provider_id="greenhouse",
            label="Greenhouse",
            boards=sources.greenhouse.boards,
            env_var="APP_SOURCES__GREENHOUSE__BOARDS",
        ),
        _board_kind(
            settings,
            provider_id="ashby",
            label="Ashby",
            boards=sources.ashby.boards,
            env_var="APP_SOURCES__ASHBY__BOARDS",
        ),
        _board_kind(
            settings,
            provider_id="lever",
            label="Lever",
            boards=sources.lever.companies,
            env_var="APP_SOURCES__LEVER__COMPANIES",
        ),
        _board_kind(
            settings,
            provider_id="bamboohr",
            label="BambooHR",
            boards=sources.bamboohr.tenants,
            env_var="APP_SOURCES__BAMBOOHR__TENANTS",
            credentials=True,
        ),
        _board_kind(
            settings,
            provider_id="teamtailor",
            label="Teamtailor",
            boards=sources.teamtailor.boards,
            env_var="APP_SOURCES__TEAMTAILOR__BOARDS",
        ),
        _board_kind(
            settings,
            provider_id="recruitee",
            label="Recruitee",
            boards=sources.recruitee.boards,
            env_var="APP_SOURCES__RECRUITEE__BOARDS",
        ),
        _board_kind(
            settings,
            provider_id="breezy",
            label="Breezy",
            boards=sources.breezy.boards,
            env_var="APP_SOURCES__BREEZY__BOARDS",
        ),
        _board_kind(
            settings,
            provider_id="personio",
            label="Personio",
            boards=sources.personio.boards,
            env_var="APP_SOURCES__PERSONIO__BOARDS",
        ),
        _board_kind(
            settings,
            provider_id="smartrecruiters",
            label="SmartRecruiters",
            boards=sources.smartrecruiters.boards,
            env_var="APP_SOURCES__SMARTRECRUITERS__BOARDS",
        ),
        _feed_kind(
            settings,
            provider_id="remotive",
            label="Remotive",
            enabled=sources.remotive.enabled,
            env_var="APP_SOURCES__REMOTIVE__ENABLED",
        ),
        _feed_kind(
            settings,
            provider_id="arbeitnow",
            label="Arbeitnow",
            enabled=sources.arbeitnow.enabled,
            env_var="APP_SOURCES__ARBEITNOW__ENABLED",
        ),
        _feed_kind(
            settings,
            provider_id="remoteok",
            label="Remote OK",
            enabled=sources.remoteok.enabled,
            env_var="APP_SOURCES__REMOTEOK__ENABLED",
        ),
        _feed_kind(
            settings,
            provider_id="himalayas",
            label="Himalayas",
            enabled=sources.himalayas.enabled,
            env_var="APP_SOURCES__HIMALAYAS__ENABLED",
        ),
        _feed_kind(
            settings,
            provider_id="weworkremotely",
            label="We Work Remotely",
            enabled=sources.weworkremotely.enabled,
            env_var="APP_SOURCES__WEWORKREMOTELY__ENABLED",
        ),
        _feed_kind(
            settings,
            provider_id="wuzzuf",
            label="Wuzzuf (experimental)",
            enabled=sources.wuzzuf.enabled,
            env_var="APP_SOURCES__WUZZUF__ENABLED",
            experimental=True,
        ),
        _feed_kind(
            settings,
            provider_id="bayt",
            label="Bayt (experimental)",
            enabled=sources.bayt.enabled,
            env_var="APP_SOURCES__BAYT__ENABLED",
            experimental=True,
        ),
    ]

    serpapi_configured = discovery.web_search_enabled and bool(discovery.serpapi_api_key.strip())
    serpapi_allowed = "serpapi_google_jobs" in settings.compliance.allowed_sources
    descriptors.append(
        ProviderDescriptor(
            provider_id="serpapi_google_jobs",
            label="SerpAPI Google Jobs",
            kind="web_search",
            transport="http",
            implemented=True,
            compliance_allowed=serpapi_allowed,
            configured=serpapi_configured,
            board_count=0,
            supports_search=True,
            supports_inspect=False,
            supports_application=False,
            supports_filters=True,
            requires_credentials=True,
            requires_boards=False,
            config_fields=(
                "APP_DISCOVERY__WEB_SEARCH_ENABLED",
                "APP_DISCOVERY__SERPAPI_API_KEY",
            ),
            status=_status(
                implemented=True, allowed=serpapi_allowed, configured=serpapi_configured
            ),
            detail=None
            if serpapi_configured
            else "the operator sets APP_DISCOVERY__WEB_SEARCH_ENABLED=true and "
            "APP_DISCOVERY__SERPAPI_API_KEY",
        )
    )

    mcp_configured = sources.mcp.enabled and bool(sources.mcp.endpoint.strip())
    mcp_allowed = "mcp" in settings.compliance.allowed_sources
    descriptors.append(
        ProviderDescriptor(
            provider_id="mcp",
            label="MCP job-search server",
            kind="mcp_bridge",
            transport="mcp",
            implemented=True,
            compliance_allowed=mcp_allowed,
            configured=mcp_configured,
            board_count=0,
            supports_search=True,
            supports_inspect=False,
            supports_application=False,
            supports_filters=True,
            requires_credentials=False,
            requires_boards=False,
            config_fields=("APP_SOURCES__MCP__ENABLED", "APP_SOURCES__MCP__ENDPOINT"),
            status=_status(implemented=True, allowed=mcp_allowed, configured=mcp_configured),
            detail=None
            if mcp_configured
            else "the operator runs an MCP job-search server and names it in "
            "APP_SOURCES__MCP__ENDPOINT",
        )
    )

    linkedin_configured = linkedin_credentials(settings) is not None
    linkedin_allowed = "linkedin" in settings.compliance.allowed_sources
    descriptors.append(
        ProviderDescriptor(
            provider_id="linkedin",
            label="LinkedIn",
            kind="social_network",
            transport="browser",
            implemented=True,
            compliance_allowed=linkedin_allowed,
            configured=linkedin_configured,
            board_count=0,
            supports_search=True,
            supports_inspect=True,
            supports_application=False,
            supports_filters=True,
            requires_credentials=True,
            requires_boards=False,
            config_fields=("APP_SOURCES__LINKEDIN__EMAIL", "APP_SOURCES__LINKEDIN__PASSWORD"),
            status=_status(
                implemented=True, allowed=linkedin_allowed, configured=linkedin_configured
            ),
            detail=None
            if linkedin_configured
            else "the operator supplies their own LinkedIn credentials; the "
            "account behind them can be restricted or banned",
        )
    )

    descriptors.extend(
        (
            _unimplemented(
                settings,
                provider_id="adzuna",
                label="Adzuna",
                kind="aggregator_api",
                env_vars=("APP_SOURCES__ADZUNA__APP_ID", "APP_SOURCES__ADZUNA__APP_KEY"),
            ),
            _unimplemented(
                settings,
                provider_id="usajobs",
                label="USAJobs",
                kind="aggregator_api",
                env_vars=("APP_SOURCES__USAJOBS__API_KEY", "APP_SOURCES__USAJOBS__EMAIL"),
            ),
            _unimplemented(
                settings,
                provider_id="google_cse",
                label="Google Custom Search",
                kind="web_search",
                env_vars=(
                    "APP_DISCOVERY__GOOGLE_CSE_API_KEY",
                    "APP_DISCOVERY__GOOGLE_CSE_CX",
                ),
            ),
        )
    )
    return tuple(descriptors)


__all__ = ["CatalogStatus", "ProviderDescriptor", "build_source_catalog"]
