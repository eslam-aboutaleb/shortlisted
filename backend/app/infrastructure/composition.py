"""The composition root's provider factories (spec §14, §15, §56, §58).

Three ports the discovery pipeline needs had no adapter on
`app.state`, so a real `POST /api/search` registered no sources,
scored nothing and could not compare a foreign salary floor.
The parts existed; nothing composed them. This module is where
they are put together, for two composition roots (the API and
the worker) to call.

Three properties the factories keep:

* **Explicit, never implicit.** Nothing here runs at import time
  and no factory reaches for a global. Every provider arrives as
  an argument, so a test substitutes a double instead of
  patching a module attribute.
* **Opt-in by construction.** A factory returns `None` for a
  capability that is not configured, and the caller leaves the
  corresponding `app.state` slot unset. Unset is a supported
  state, not a fault: the discovery pipeline then records an
  empty cycle and reports `SALARY_UNKNOWN` rather than
  inventing a source or a rate.
* **Nothing is registered that policy forbids.** Job sources go
  through the compliance allow-list (spec §11) and a source the
  policy refuses is left unregistered, with the reason logged.
  An unregistered source fails closed; a registered one that
  scraped a site it must not is a legal problem.

**Which sources can be registered today.** `GreenhouseSource`
needs the deployment-supplied board tokens in
`SourcesSettings.greenhouse`, and `GenericSource` has no search path
(a pasted URL is one posting, not a corpus).
The opt-in `SerpApiGoogleJobsSource` uses the authorized SerpAPI
Google Jobs endpoint and may return provenance links hosted by
LinkedIn, Indeed, and other boards; it never fetches those boards
directly. The zero-auth board adapters — `AshbySource`,
`LeverSource`, `BambooHRSource` and `TeamtailorSource` — need
only the board slug, posting slug or tenant a deployment lists,
and the board-wide `RemotiveSource` and `ArbeitnowSource` need
no configuration at all; a builder returns them only for the
boards a deployment names, or, for the board-wide feeds, when
the composition root decides a deployment wants them. A bare
`build_source_registry()` remains empty unless a deployment
supplies sources, while the composition roots call
`build_configured_sources` to learn what this deployment named:
its Greenhouse boards, the Ashby, Lever, BambooHR and Teamtailor
boards it lists, the board-wide feeds it switched on, and the
opt-in SerpAPI source. One function, so the API and the worker
cannot disagree about what is searched.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlsplit

import httpx

from app.application.matching.cascade import FitScoringCascade
from app.application.matching.fit_analysis import FitAnalysisAgent
from app.config.settings import Settings
from app.domain.candidate.career import CareerFact
from app.domain.common.clock import Clock, SystemClock
from app.domain.common.errors import BlockedError, PermanentError
from app.domain.common.ids import CandidateId
from app.domain.common.text_norm import stable_hash
from app.domain.job.events import JobScorer, ScoreOutcome
from app.domain.job.job import Job
from app.domain.job_search.preferences import SearchPreferences
from app.domain.ports import (
    ATSAdapter,
    EmbeddingProvider,
    FXRateProvider,
    JobQuery,
    JobSource,
    LLMProvider,
    RawJob,
)
from app.infrastructure.ats.ashby import AshbyAdapter
from app.infrastructure.ats.greenhouse import GreenhouseAdapter
from app.infrastructure.ats.lever import LeverAdapter
from app.infrastructure.ats.registry import ATSAdapterRegistry
from app.infrastructure.ats.workable import WorkableAdapter
from app.infrastructure.ats.workday import WorkdayAdapter
from app.infrastructure.fx.frankfurter import (
    FrankfurterRateProvider,
    build_frankfurter_provider,
)
from app.infrastructure.mcp.client import McpClient
from app.infrastructure.mcp.mail_search import McpMailSearch
from app.infrastructure.retrieval.hybrid import HybridRetriever
from app.infrastructure.sources.arbeitnow import ArbeitnowSource
from app.infrastructure.sources.ashby import AshbySource
from app.infrastructure.sources.bamboohr import BambooHRSource
from app.infrastructure.sources.bayt import BaytSource
from app.infrastructure.sources.board_registry import load_boards
from app.infrastructure.sources.compliance import CompliancePolicy, SourceMode
from app.infrastructure.sources.himalayas import HimalayasSource
from app.infrastructure.sources.lever import LeverSource
from app.infrastructure.sources.linkedin import LinkedInBrowser, LinkedInSource
from app.infrastructure.sources.mcp import MCPSource
from app.infrastructure.sources.registry import SourceRegistry
from app.infrastructure.sources.remoteok import RemoteOkSource
from app.infrastructure.sources.remotive import RemotiveSource
from app.infrastructure.sources.serpapi import SerpApiGoogleJobsSource
from app.infrastructure.sources.small_boards import SMALL_BOARD_SOURCES
from app.infrastructure.sources.teamtailor import TeamtailorSource
from app.infrastructure.sources.weworkremotely import WeWorkRemotelySource
from app.infrastructure.sources.workable import WorkableSource
from app.infrastructure.sources.wuzzuf import WuzzufSource

logger = logging.getLogger(__name__)

#: How the vendor ATS adapters are registered, most specific host first.
#:
#: `ATSAdapterRegistry` refuses a host pattern two adapters claim, so this
#: tuple is the single place that could ever hold a duplicate. The generic
#: adapter is not in it: it is the registry's own fallback, not a platform.
ATS_ADAPTERS: tuple[type[ATSAdapter], ...] = cast(
    "tuple[type[ATSAdapter], ...]",
    (GreenhouseAdapter, LeverAdapter, AshbyAdapter, WorkdayAdapter, WorkableAdapter),
)


# ---------------------------------------------------------------------------
# Job sources
# ---------------------------------------------------------------------------


def build_source_registry(
    settings: Settings,
    *,
    job_sources: Sequence[JobSource] = (),
    compliance: CompliancePolicy | None = None,
    modes: dict[str, SourceMode] | None = None,
) -> SourceRegistry:
    """A registry holding the sources a deployment supplies.

    Registration is gated by the spec §11 allow-list, and a source
    the policy refuses is *skipped*, not raised on: one unlisted
    source must not stop the rest of the process from starting. The
    refusal is logged with the source's own name and nothing else -
    no credential, no URL.

    A registration is keyed by `(name, identity)`, so several
    boards of one kind are several registrations and every one of
    them is kept: a deployment that lists five boards of one kind
    registers five sources. The identity is read off the source
    when it describes one — `GreenhouseSource` reports its board
    token — and stated by the caller when it does not, which is
    what `_stating_their_board` does for the board-scoped
    adapters whose board is private. Only a repeated *pair* is
    skipped — the same board registered twice — which is right
    for a deliberate registration but wrong for a composition
    root, so it is logged rather than raised on and the first
    stays.

    `modes` says how each source will be used, because the policy
    is mode-sensitive (LinkedIn may never search). A source with no
    stated mode is registered for `SEARCH`, which is the mode the
    discovery pipeline uses and the one policy is strictest about.
    """
    registry = SourceRegistry(
        compliance=compliance
        if compliance is not None
        else CompliancePolicy(
            settings.compliance,
            linkedin_search=linkedin_credentials(settings) is not None,
        )
    )
    for source in job_sources:
        mode = (modes or {}).get(source.name, SourceMode.SEARCH)
        try:
            registry.register_job_source(source, mode=mode)
        except BlockedError:
            logger.warning(
                "job source left unregistered: the compliance policy refuses it",
                extra={"source": source.name, "mode": mode.value},
            )
        except PermanentError:
            logger.warning(
                "job source left unregistered: another source already holds that name and identity",
                extra={"source": source.name, "mode": mode.value},
            )
    return registry


def build_greenhouse_sources(
    settings: Settings,  # noqa: ARG001 - one signature for every source builder
    *,
    boards: Sequence[str],
    client: httpx.AsyncClient | None = None,
) -> tuple[JobSource, ...]:
    """One `GreenhouseSource` per configured public board.

    A board token is a public board identifier, not a credential -
    Greenhouse's boards API needs no key - but it is still the
    deployment's choice which boards to watch, so the list is an
    argument and never a default. A blank token is dropped: it
    would register a source that refuses every query. A token
    listed twice is one board, and the order the deployment gave
    is the order the sources come back in.

    Each source reports its board token as its `identity`, which is
    what lets the registry keep them apart: `name` stays
    `greenhouse` for all of them, because that is the kind
    `RawJob.source` and the rest of the domain read.
    """
    from app.infrastructure.sources.greenhouse import GreenhouseSource

    tokens = [board.strip() for board in boards if board and board.strip()]
    if not tokens:
        return ()
    return tuple(
        GreenhouseSource(board, client=client, company=board) for board in dict.fromkeys(tokens)
    )


class _BoardSource:
    """A board-scoped source that states the board it watches.

    `JobSource` declares `name` — the kind — and nothing else, and the four
    board-scoped adapters (Ashby, Lever, BambooHR, Teamtailor) hold their
    board in a private attribute with no public accessor, so they cannot
    tell the registry which board of their kind they are. `GreenhouseSource`
    answers for itself; these four cannot, and this module may not widen the
    domain port to make them.

    So the composition path states it, which is the path
    `SourceRegistry.register_job_source`'s own `identity` argument documents:
    the caller holds the board, so the caller names it. Everything else is
    delegated unchanged, so the adapter the registry holds is the adapter
    the pipeline talks to — its transport, its pacing, its parser — with
    the board identity added on top.
    """

    def __init__(self, source: JobSource, *, identity: str) -> None:
        self._source = source
        self._identity = identity
        #: The kind, carried through unchanged. A plain attribute rather
        #: than a property because `JobSource` declares `name` as a
        #: settable variable, the way every adapter declares it.
        self.name = source.name

    @property
    def identity(self) -> str:
        """Which board of `name`'s kind this registration is about."""
        return self._identity

    @property
    def requires_credentials(self) -> bool:
        return self._source.requires_credentials

    async def is_configured(self) -> bool:
        return await self._source.is_configured()

    async def search(self, query: JobQuery) -> list[RawJob]:
        return await self._source.search(query)

    async def get_job(self, job_url: str) -> RawJob:
        return await self._source.get_job(job_url)

    async def supports_application(self) -> bool:
        return await self._source.supports_application()

    async def close(self) -> None:
        await self._source.close()


def _stating_their_board(
    built: tuple[JobSource, ...],
    boards: Sequence[str],
) -> tuple[JobSource, ...]:
    """Each built source paired with the board it was built from.

    A builder cleans its list — blank dropped, duplicates collapsed in
    order — so the *i*-th source it returns is the *i*-th board that
    survived. The lists this pairs come from `BoardTokens`, which already
    did exactly that cleaning, so the two are always the same length;
    `strict=True` says so out loud, because a pairing that quietly fell
    behind would watch the wrong board under the right name.
    """
    return tuple(
        _BoardSource(source, identity=board) for source, board in zip(built, boards, strict=True)
    )


def build_mcp_source(
    settings: Settings, *, client: httpx.AsyncClient | None = None
) -> MCPSource | None:
    """The MCP searcher, or None when it is off or has no endpoint.

    Off is a real off: with ``mcp.enabled`` false, or an endpoint the
    operator never named, no source is built and nothing is watched — the
    composition root follows the same rule every opt-in board follows.
    """
    config = settings.sources.mcp
    if not config.enabled or not config.endpoint.strip():
        return None
    return MCPSource(
        endpoint=config.endpoint,
        tool_name=config.tool_name,
        search_arg=config.search_arg,
        api_key=config.api_key,
        client=client,
    )


def build_mail_search(settings: Settings, *, candidate_id: str) -> McpMailSearch | None:
    """The read-only mailbox search, or None when it is off or has no endpoint.

    The operator's endpoint is its own allowlist: the one host named in
    settings is the only host the client may reach.
    """
    config = settings.mail_confirmation
    endpoint = config.endpoint.strip()
    if not config.enabled or not endpoint:
        return None
    host = urlsplit(endpoint).hostname or ""
    client = McpClient(
        endpoint,
        candidate_id=candidate_id,
        allowed_hosts=frozenset({host}),
        api_key=config.api_key.get_secret_value(),
        read_tools=frozenset({config.search_tool, config.read_tool}),
    )
    return McpMailSearch(
        client,
        search_tool=config.search_tool,
        read_tool=config.read_tool,
        query_arg=config.query_arg,
        limit_arg=config.limit_arg,
        id_arg=config.id_arg,
    )


def linkedin_credentials(settings: Settings) -> tuple[str, str] | None:
    """The operator's own LinkedIn credentials, when they supplied any.

    Their presence is the source's entire opt-in: no credentials, no
    source, no LinkedIn traffic. `enabled` is the kill-switch for a
    deployment that keeps credentials on disk but wants the source off.
    """
    config = settings.sources.linkedin
    if not config.enabled or not config.email.strip():
        return None
    password = config.password.get_secret_value()
    if not password:
        return None
    return config.email.strip(), password


def build_linkedin_source(
    settings: Settings, *, browser_factory: Any = None
) -> LinkedInSource | None:
    """The LinkedIn source, or None when no credentials were supplied.

    Credentials-driven, not flag-driven: the moment the operator puts
    their own LinkedIn credentials in settings the source is built and
    runs directly. That supply is the informed opt-in the spec §11
    policy records; without it no source is built, no browser profile
    is touched and no LinkedIn host is reachable. Registration still
    has to pass the policy in `build_source_registry`.
    """
    credentials = linkedin_credentials(settings)
    if credentials is None:
        return None
    return LinkedInSource(
        config=settings.sources.linkedin,
        opt_in=True,
        email=credentials[0],
        password=credentials[1],
        browser_settings=settings.browser,
        browser_factory=browser_factory,
    )


def build_linkedin_browser(settings: Settings, *, headless: bool) -> LinkedInBrowser:
    """The persistent-profile browser the LinkedIn session handoff uses.

    Called by the session endpoint to open the headed window a person
    signs in through. Credentials are never stored or asked for: the
    profile directory holds whatever LinkedIn itself sets.
    """
    return LinkedInBrowser(
        settings.browser,
        profile_dir=settings.sources.linkedin.profile_dir,
        headless=headless,
    )


def build_configured_sources(settings: Settings) -> tuple[JobSource, ...]:
    """The job sources this deployment's configuration asks for.

    Both composition roots build this one tuple — the API's
    `_publish_providers` and the worker's `build_runtime` — so a real
    `POST /api/search` and a scheduled discovery run discover the
    same boards instead of two answers to the same configuration.
    Registration still goes through `build_source_registry`, which
    applies the spec §11 allow-list and skips what it refuses.

    Everything here is configured and empty by default:

    * the Greenhouse boards the deployment names, from
      `APP_SOURCES__GREENHOUSE__BOARDS`. Never a default: a board is
      the deployment's choice, not this module's. Every board in the
      list is a source in this tuple, each carrying its token as its
      identity, so `build_source_registry` registers all of them.
    * the Ashby, Lever, BambooHR and Teamtailor boards it names, from
      their own list settings. Same rule: no list, no source. Each
      carries its board as its identity through `_stating_their_board`,
      because those adapters publish none — without it the second board
      of a kind would be refused as a duplicate and an operator who
      listed three boards would discover one.
    * the board-wide Remotive and Arbeitnow feeds, each behind its own
      `APP_SOURCES__<SOURCE>__ENABLED` switch, because those two need
      no list to name and the deployment's own decision is the only
      one left to make.
    * the opt-in SerpAPI Google Jobs source, which needs its own
      explicit settings - a key and `APP_DISCOVERY__WEB_SEARCH_ENABLED`
      - and is `None` without them.
    """
    found = load_boards(settings.sources.discovered_boards_file)
    greenhouse_boards = _joined(settings.sources.greenhouse.boards, found.get("greenhouse"))
    sources: list[JobSource] = list(build_greenhouse_sources(settings, boards=greenhouse_boards))
    ashby_boards = _joined(settings.sources.ashby.boards, found.get("ashby"))
    sources.extend(
        _stating_their_board(build_ashby_sources(settings, boards=ashby_boards), ashby_boards)
    )
    lever_companies = _joined(settings.sources.lever.companies, found.get("lever"))
    sources.extend(
        _stating_their_board(
            build_lever_sources(settings, companies=lever_companies), lever_companies
        )
    )
    bamboohr_tenants = settings.sources.bamboohr.tenants
    sources.extend(
        _stating_their_board(
            build_bamboohr_sources(settings, tenants=bamboohr_tenants), bamboohr_tenants
        )
    )
    teamtailor_boards = settings.sources.teamtailor.boards
    sources.extend(
        _stating_their_board(
            build_teamtailor_sources(settings, boards=teamtailor_boards), teamtailor_boards
        )
    )
    for kind in SMALL_BOARD_SOURCES:
        named = _joined(getattr(settings.sources, kind).boards, found.get(kind))
        sources.extend(_stating_their_board(build_small_board_sources(kind, named), named))
    workable_accounts = _joined(settings.sources.workable.accounts, found.get("workable"))
    sources.extend(
        _stating_their_board(
            build_workable_sources(settings, accounts=workable_accounts), workable_accounts
        )
    )
    if settings.sources.remotive.enabled:
        sources.append(build_remotive_source(settings))
    if settings.sources.arbeitnow.enabled:
        sources.append(build_arbeitnow_source(settings))
    if settings.sources.remoteok.enabled:
        sources.append(build_remoteok_source(settings))
    if settings.sources.himalayas.enabled:
        sources.append(HimalayasSource())
    if settings.sources.weworkremotely.enabled:
        sources.append(WeWorkRemotelySource())
    if settings.sources.wuzzuf.enabled:
        sources.append(WuzzufSource())
    if settings.sources.bayt.enabled:
        sources.append(BaytSource())
    serpapi = build_serpapi_source(settings)
    if serpapi is not None:
        sources.append(serpapi)
    mcp = build_mcp_source(settings)
    if mcp is not None:
        sources.append(mcp)
    linkedin = build_linkedin_source(settings)
    if linkedin is not None:
        sources.append(linkedin)
    return tuple(sources)


def _joined(named: Sequence[str], found: Sequence[str] | None) -> tuple[str, ...]:
    """The boards an operator named, then the discovered ones, each once."""
    return tuple(dict.fromkeys([*named, *(found or ())]))


def build_ashby_sources(
    settings: Settings,  # noqa: ARG001 - one signature for every source builder
    *,
    boards: Sequence[str],
    client: httpx.AsyncClient | None = None,
) -> tuple[JobSource, ...]:
    """One `AshbySource` per configured public board.

    A board slug is a public board identifier, not a
    credential - Ashby's posting API needs no key - but it
    is still the deployment's choice which boards to watch,
    so the list is an argument and never a default. A blank
    slug is dropped: it would register a source that refuses
    every query.

    `build_configured_sources` supplies the deployment's
    `APP_SOURCES__ASHBY__BOARDS` list here, and pairs what comes
    back with the board each source watches.
    """
    slugs = [board.strip() for board in boards if board and board.strip()]
    if not slugs:
        return ()
    return tuple(AshbySource(slug, client=client, company=slug) for slug in dict.fromkeys(slugs))


def build_lever_sources(
    settings: Settings,  # noqa: ARG001 - one signature for every source builder
    *,
    companies: Sequence[str],
    client: httpx.AsyncClient | None = None,
) -> tuple[JobSource, ...]:
    """One `LeverSource` per configured public board.

    A company handle is a public board identifier, not a
    credential - Lever's postings API needs no key - but it
    is still the deployment's choice which boards to watch,
    so the list is an argument and never a default. A blank
    handle is dropped: it would register a source that refuses
    every query.

    `build_configured_sources` supplies the deployment's
    `APP_SOURCES__LEVER__COMPANIES` list here, and pairs what
    comes back with the company each source watches.
    """
    handles = [company.strip() for company in companies if company and company.strip()]
    if not handles:
        return ()
    return tuple(LeverSource(handle, client=client) for handle in dict.fromkeys(handles))


def build_workable_sources(
    settings: Settings,  # noqa: ARG001 - one signature for every source builder
    *,
    accounts: Sequence[str],
    client: httpx.AsyncClient | None = None,
) -> tuple[JobSource, ...]:
    """One `WorkableSource` per configured public account.

    An account slug is a public board identifier, not a
    credential, but it is still the deployment's choice which
    accounts to watch, so the list is an argument and never a
    default. A blank slug is dropped.
    """
    slugs = [account.strip() for account in accounts if account and account.strip()]
    if not slugs:
        return ()
    return tuple(WorkableSource(slug, client=client) for slug in dict.fromkeys(slugs))


def build_bamboohr_sources(
    settings: Settings,  # noqa: ARG001 - one signature for every source builder
    *,
    tenants: Sequence[str],
    client: httpx.AsyncClient | None = None,
) -> tuple[JobSource, ...]:
    """One `BambooHRSource` per configured tenant.

    A tenant subdomain is a public board identifier, not a
    credential - BambooHR's careers API needs no key - but
    it is still the deployment's choice which tenants to
    watch, so the list is an argument and never a default.
    A blank tenant is dropped: it would register a source
    that refuses every query.

    `build_configured_sources` supplies the deployment's
    `APP_SOURCES__BAMBOOHR__TENANTS` list here, and pairs what
    comes back with the tenant each source watches.
    """
    names = [tenant.strip() for tenant in tenants if tenant and tenant.strip()]
    if not names:
        return ()
    return tuple(
        BambooHRSource(tenant, client=client, company=tenant) for tenant in dict.fromkeys(names)
    )


def build_teamtailor_sources(
    settings: Settings,  # noqa: ARG001 - one signature for every source builder
    *,
    boards: Sequence[str],
    client: httpx.AsyncClient | None = None,
) -> tuple[JobSource, ...]:
    """One `TeamtailorSource` per configured public board.

    A board slug is a public board identifier, not a
    credential - Teamtailor's jobs feed needs no key - but
    it is still the deployment's choice which boards to
    watch, so the list is an argument and never a default.
    A blank slug is dropped: it would register a source
    that refuses every query.

    `build_configured_sources` supplies the deployment's
    `APP_SOURCES__TEAMTAILOR__BOARDS` list here, and pairs what
    comes back with the board each source watches.
    """
    slugs = [board.strip() for board in boards if board and board.strip()]
    if not slugs:
        return ()
    return tuple(
        TeamtailorSource(slug, client=client, company=slug) for slug in dict.fromkeys(slugs)
    )


def build_small_board_sources(
    kind: str,
    boards: Sequence[str],
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[JobSource, ...]:
    """One source per named Recruitee, Breezy, Personio or SmartRecruiters board."""
    names = [board.strip() for board in boards if board and board.strip()]
    factory = SMALL_BOARD_SOURCES[kind]
    return tuple(factory(name, client=client) for name in dict.fromkeys(names))


def build_remotive_source(
    settings: Settings,
    *,
    client: httpx.AsyncClient | None = None,
) -> RemotiveSource:
    """The board-wide `RemotiveSource`.

    The feed is board-wide and needs neither a tenant nor a
    key, so the source is always configured; whether a
    deployment wants board-wide aggregation at all is the
    composition root's call, and only then is this builder
    invoked. The base URL comes from settings, because a
    deployment that runs a mirror should point at it without
    a code change.

    The call is gated on `APP_SOURCES__REMOTIVE__ENABLED`, read
    in `build_configured_sources` before this is called: the
    builder builds what it is asked for, and off is the
    default that keeps it from being asked.
    """
    return RemotiveSource(
        base_url=settings.sources.remotive.remotive_base_url,
        client=client,
    )


def build_arbeitnow_source(
    settings: Settings,  # noqa: ARG001 - one signature for every source builder
    *,
    client: httpx.AsyncClient | None = None,
) -> ArbeitnowSource:
    """The board-wide `ArbeitnowSource`.

    Like Remotive, the feed is board-wide and needs no
    configuration, so the source is always configured; the
    composition root decides whether a deployment wants
    board-wide aggregation, and only then calls this. The
    decision is `APP_SOURCES__ARBEITNOW__ENABLED`, read in
    `build_configured_sources` before this is called.
    """
    return ArbeitnowSource(client=client)


def build_remoteok_source(
    settings: Settings,  # noqa: ARG001 - kept for builder symmetry
    *,
    client: httpx.AsyncClient | None = None,
) -> RemoteOkSource:
    """The board-wide `RemoteOkSource`, gated on `APP_SOURCES__REMOTEOK__ENABLED`."""
    return RemoteOkSource(client=client)


def build_serpapi_source(
    settings: Settings,
    *,
    client: httpx.AsyncClient | None = None,
) -> SerpApiGoogleJobsSource | None:
    """Build the authorized Google Jobs provider when explicitly enabled.

    The pacing and the page cap come from settings, because they are
    budget, not preference: a deployment that pays per request may lower
    both without a code change and none of them is hard-coded per user.

    `client`, when supplied, is shared with the caller's other sources
    and stays the caller's to close. Without one the source builds its
    own lazily and `close_sources` closes it with the source.
    """
    if not settings.discovery.web_search_enabled:
        return None
    api_key = settings.discovery.serpapi_api_key.strip()
    if not api_key:
        return None
    return SerpApiGoogleJobsSource(
        api_key,
        client=client,
        max_pages=settings.discovery.serpapi_max_pages,
        rate_limit_per_host_rps=settings.discovery.rate_limit_per_host_rps,
    )


async def close_sources(registry: SourceRegistry | None) -> None:
    """Close every source the registry holds.

    An adapter's `close()` is idempotent and quiet about its own
    failures, so one stuck transport cannot abort the rest of the
    teardown. A `None` registry is the "nothing was configured" state
    and closes nothing, which is why a deployment with no sources needs
    no special case at shutdown.
    """
    if registry is None:
        return
    for source in registry.job_sources():
        await source.close()


# ---------------------------------------------------------------------------
# Exchange rates
# ---------------------------------------------------------------------------


#: The FX providers this tree ships an adapter for. `FXProviderName` also
#: names exchangeratehost, openexchangerates and manual, which have no
#: adapter: a rate from them would be invented, so they are unsupported.
IMPLEMENTED_FX_PROVIDERS: frozenset[str] = frozenset({"frankfurter"})


def fx_provider_status(settings: Settings) -> tuple[str, str | None]:
    """The honest state of FX configuration: `(status, reason)`.

    `status` is `disabled` (switched off, no third-party call),
    `active` (an implemented provider will be built) or `unsupported`
    (the named provider has no adapter, so `build_fx_provider` returns
    `None` and every cross-currency floor answers `SALARY_UNKNOWN`).
    Credentials for an unsupported provider never make it `active`.
    """
    if not settings.fx.enabled:
        return "disabled", "APP_FX__ENABLED is off"
    name = settings.fx.default_provider
    if name in IMPLEMENTED_FX_PROVIDERS:
        return "active", None
    return "unsupported", f"no adapter is implemented for FX provider {name!r}: FX_UNAVAILABLE"


def build_fx_provider(
    settings: Settings,
    *,
    client: httpx.AsyncClient | None = None,
    clock: Clock | None = None,
) -> FXRateProvider | None:
    """The provider `FXSettings.default_provider` names, or `None`.

    `None` means "this tree cannot build that provider yet" and
    leaves `app.state.fx_provider` unset, which is the state the
    discovery router already handles: every cross-currency
    comparison answers `SALARY_UNKNOWN`. The credentialed
    providers named by `FXProviderName` are not implemented, so
    they are not faked - a provider that returned a plausible
    number would be a hard-coded exchange rate wearing a
    credential's name.

    `APP_FX__ENABLED` is read first, because it is the deployment's
    own decision about whether rates are fetched at all: off is the
    default and it means no HTTP call to a third party. The switch is
    checked before the provider, so no credential and no URL is even
    named when it is off.
    """
    name = settings.fx.default_provider
    if not settings.fx.enabled:
        logger.warning(
            "no FX provider was built: exchange rates are switched off, "
            "so cross-currency salary floors stay unknown",
            extra={"switch": "APP_FX__ENABLED", "provider": name},
        )
        return None
    if name in IMPLEMENTED_FX_PROVIDERS:
        return cast("FXRateProvider", build_frankfurter_provider(client=client, clock=clock))
    logger.warning(
        "no FX provider is implemented for the configured provider; "
        "cross-currency salary floors stay unknown",
        extra={"provider": name},
    )
    return None


# ---------------------------------------------------------------------------
# Fit scoring
# ---------------------------------------------------------------------------


class DatabaseFitScorer:
    """The pipeline's `JobScorer`, over the candidate's own facts.

    `FitScoringCascade` is candidate-scoped: it holds the career
    facts it checks requirements against and retrieves evidence
    from. Those facts live in the database and change while the
    process runs, so the cascade cannot be built once at startup
    and kept: it would score every posting of a week against a
    snapshot of the CV from that morning.

    So the facts are read per `score` call, on their own short
    transaction, and the cascade is memoised against a digest of
    them. Unchanged facts reuse the cascade *and its caches* -
    which is what makes a second run of the same posting free -
    and a changed fact set rebuilds it. Nothing is cached across a
    change to the thing it depends on.
    """

    def __init__(
        self,
        *,
        llm: LLMProvider,
        embeddings: EmbeddingProvider,
        uow_factory: Callable[[], Any],
        candidate_id: CandidateId,
        clock: Clock,
        similarity_threshold: float | None = None,
    ) -> None:
        self._llm = llm
        self._embeddings = embeddings
        self._uow_factory = uow_factory
        self._candidate_id = candidate_id
        self._clock = clock
        self._similarity_threshold = similarity_threshold
        self._digest: str | None = None
        self._cascade: FitScoringCascade | None = None

    async def score(self, job: Job, *, preferences: SearchPreferences) -> ScoreOutcome:
        cascade = await self._cascade_for_current_facts()
        return await cascade.score(job, preferences=preferences)

    async def _cascade_for_current_facts(self) -> FitScoringCascade:
        facts = await self._facts()
        digest = _facts_digest(facts)
        if self._cascade is None or digest != self._digest:
            self._cascade = _build_cascade(
                llm=self._llm,
                embeddings=self._embeddings,
                candidate_id=self._candidate_id,
                facts=facts,
                clock=self._clock,
                similarity_threshold=self._similarity_threshold,
            )
            self._digest = digest
        return self._cascade

    async def _facts(self) -> tuple[CareerFact, ...]:
        factory = self._uow_factory
        async with factory() as uow:
            repositories = uow.repositories
            if repositories is None:
                raise PermanentError(
                    "the Unit ofWork is not active",
                    details={"uow_type": type(uow).__name__},
                )
            facts = await repositories.career_facts.list_for_candidate(
                candidate_id=self._candidate_id
            )
            await uow.commit()
        return tuple(facts)


def _build_cascade(
    *,
    llm: LLMProvider,
    embeddings: EmbeddingProvider,
    candidate_id: CandidateId,
    facts: Sequence[CareerFact],
    clock: Clock,
    similarity_threshold: float | None,
) -> FitScoringCascade:
    analyzer = FitAnalysisAgent(
        llm,
        HybridRetriever(facts, embeddings),
        candidate_id=candidate_id,
    )
    cascade_kwargs: dict[str, Any] = {}
    if similarity_threshold is not None:
        cascade_kwargs["similarity_threshold"] = similarity_threshold
    return FitScoringCascade(
        analyzer=analyzer,
        embeddings=embeddings,
        candidate_id=candidate_id,
        facts=facts,
        clock=clock,
        **cascade_kwargs,
    )


def _facts_digest(facts: Sequence[CareerFact]) -> str:
    """A digest of the facts a cascade's answer depends on.

    Over the fields the cascade reads - category, title,
    organization, description and the dates - so a fact that
    cannot change an answer does not invalidate the caches, and one
    that can does.
    """
    return stable_hash(
        *(
            "|".join(
                (
                    str(fact.id),
                    fact.category.value,
                    fact.title,
                    fact.organization or "",
                    fact.description or "",
                    str(fact.started_on or ""),
                    str(fact.ended_on or ""),
                    str(fact.months_duration or ""),
                )
            )
            for fact in facts
        )
    )


def build_job_scorer(
    settings: Settings,
    *,
    llm: LLMProvider | None,
    embeddings: EmbeddingProvider | None,
    uow_factory: Callable[[], Any],
    candidate_id: CandidateId,
    clock: Clock | None = None,
) -> JobScorer | None:
    """The fit-scoring cascade, when it is switched on and both model ports exist.

    `None` when either port is missing. A cascade without embeddings
    would prune every posting at the pre-screen, and one without an
    LLM would fail at stage three: both are worse than scoring
    nothing, which is the state an unwired pipeline is honestly in.

    `APP_SCORING__ENABLED=false` is the other reason, and it is read
    first: an operator who spent the money on the ports but wants
    discovery without a shortlist must be able to say so without
    unconfiguring the model. It is the pipeline's scoring that stops;
    the rest of the LLM surface keeps its ports.
    """
    if not settings.scoring.enabled:
        logger.warning(
            "no fit scorer was built: postings will not be scored, "
            "and the rest of the LLM surface is unaffected",
            extra={"switch": "APP_SCORING__ENABLED"},
        )
        return None
    if llm is None or embeddings is None:
        logger.warning(
            "no fit scorer was built: the pipeline will not score postings",
            extra={"has_llm": llm is not None, "has_embeddings": embeddings is not None},
        )
        return None
    return DatabaseFitScorer(
        llm=llm,
        embeddings=embeddings,
        uow_factory=uow_factory,
        candidate_id=candidate_id,
        clock=clock or SystemClock(),
    )


def build_embeddings(settings: Settings) -> EmbeddingProvider | None:
    """The LiteLLM embedding provider, when one can be constructed."""
    if settings.llm.embedding_mode == "local":
        from importlib.util import find_spec

        if find_spec("fastembed") is None:
            logger.warning(
                "local embedding dependency is unavailable; reinstall the plugin runtime"
            )
            return None
        from app.infrastructure.embeddings.local import LocalEmbeddingProvider

        return cast("EmbeddingProvider", LocalEmbeddingProvider(settings))
    if settings.llm.gateway_mode == "codex" and not settings.llm.api_key:
        return None
    from app.infrastructure.embeddings.litellm_embeddings import LiteLLMEmbeddingProvider

    try:
        provider = LiteLLMEmbeddingProvider(settings)
    except Exception:
        logger.warning("embedding provider unavailable; fit scoring stays off", exc_info=True)
        return None
    # `EmbeddingProvider` declares `model` and `dimensions` as attributes and
    # the LiteLLM provider exposes both as read-only properties, so mypy will
    # not match them structurally. The port is what the cascade depends on and
    # the provider satisfies it at runtime; the cast says exactly that and no
    # more.
    return cast("EmbeddingProvider", provider)


# ---------------------------------------------------------------------------
# ATS adapters
# ---------------------------------------------------------------------------


def build_ats_registry() -> ATSAdapterRegistry:
    """Every vendor adapter in the tree, behind the generic fallback.

    Credential-free and host-disjoint, so this is safe to build in
    any process: an adapter is consulted only for a URL whose host
    it claims, and every other URL still resolves to the generic
    adapter. Registration order is the resolution order, which is
    why the tuple is ordered rather than a set.
    """
    registry = ATSAdapterRegistry()
    for adapter in ATS_ADAPTERS:
        registry.register_ats(adapter())
    return registry


# ---------------------------------------------------------------------------
# The bundle
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RuntimeProviders:
    """What `create_app` puts on `app.state`.

    Every field is optional and `None` is a supported value: the
    app builds and runs with none of them, which is what lets the
    test suite run with no network and no model.
    """

    sources: SourceRegistry | None = None
    scorer: JobScorer | None = None
    fx_provider: FXRateProvider | None = None


__all__ = [
    "ATS_ADAPTERS",
    "DatabaseFitScorer",
    "FrankfurterRateProvider",
    "RuntimeProviders",
    "build_arbeitnow_source",
    "build_ashby_sources",
    "build_ats_registry",
    "build_bamboohr_sources",
    "build_configured_sources",
    "build_embeddings",
    "build_fx_provider",
    "build_greenhouse_sources",
    "build_job_scorer",
    "build_lever_sources",
    "build_linkedin_browser",
    "build_linkedin_source",
    "build_mcp_source",
    "build_remoteok_source",
    "build_remotive_source",
    "build_serpapi_source",
    "build_small_board_sources",
    "build_source_registry",
    "build_teamtailor_sources",
    "build_workable_sources",
    "close_sources",
    "linkedin_credentials",
]
