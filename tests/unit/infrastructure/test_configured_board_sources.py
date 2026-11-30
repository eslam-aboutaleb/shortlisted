"""Every configured zero-auth board source registers, in both roots.

Plan 33 gave Greenhouse a board list and Plan 34 keyed a registration
on `(name, identity)`; the plumbing that made five Greenhouse boards
five registrations is what these six sources now use:

* Ashby, Lever, BambooHR and Teamtailor each take a public board
  identifier a deployment lists (`boards`, `companies`, `tenants`).
* Remotive and Arbeitnow are board-wide feeds that need no list at
  all, so each has one `enabled` switch instead.

The property under test is parity: `build_configured_sources` is what
the API's `create_app` state and the worker's `build_runtime` both
read, so one configured list is one answer in two processes — and
every board of it registers, rather than the second one of each kind
being refused as a duplicate and dropped on the floor.

No network: no builder here is called with a transport that reaches
out, and the two board-wide feeds are only ever built, never searched.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from app.config.settings import Settings
from app.infrastructure.composition import build_configured_sources, build_source_registry
from app.infrastructure.sources.remotive import RemotiveSource

pytestmark = pytest.mark.unit

#: The model roles `LLMSettings` requires before any `Settings` can be built,
#: so a settings object under test needs nothing but the sources group.
MODEL_ROLES = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

#: Two boards per kind, so a kind that lost its identity would show up as a
#: *missing* source rather than as an off-by-one nobody notices.
BOARDS = ("acme", "beta")

#: What a deployment that named everything should end up watching, in the
#: order `build_configured_sources` builds them.
ALL_KINDS: tuple[tuple[str, str], ...] = (
    ("ashby", "acme"),
    ("ashby", "beta"),
    ("lever", "acme"),
    ("lever", "beta"),
    ("bamboohr", "acme"),
    ("bamboohr", "beta"),
    ("teamtailor", "acme"),
    ("teamtailor", "beta"),
)


ALL_FEEDS = (
    "remotive",
    "arbeitnow",
    "remoteok",
    "himalayas",
    "weworkremotely",
    "wuzzuf",
    "bayt",
)
_FEEDS_OFF = {name: {"enabled": False} for name in ALL_FEEDS}


def _settings(**overrides: object) -> Settings:
    """Settings with no dotenv; the free board-wide feeds start switched off.

    The feeds are on by default in the product (see
    `test_free_board_feeds_are_on_by_default`), so these tests switch them off
    first and each test turns on only the feed it is about.
    """
    sources = {**_FEEDS_OFF, **dict(overrides.pop("sources", {}) or {})}  # type: ignore[call-overload]
    return Settings(_env_file=None, llm={"models": MODEL_ROLES}, sources=sources, **overrides)


def _configured(**overrides: object) -> Settings:
    """A deployment that named two boards of every board-scoped kind."""
    return _settings(
        sources={
            "ashby": {"boards": BOARDS},
            "lever": {"companies": BOARDS},
            "bamboohr": {"tenants": BOARDS},
            "teamtailor": {"boards": BOARDS},
            "remotive": {"enabled": True},
            "arbeitnow": {"enabled": True},
        },
        **overrides,
    )


def _identity_of(source: Any) -> str:
    """The board a source is registered under, "" when it states none."""
    return str(getattr(source, "identity", "") or "")


def _registrations(sources: tuple[Any, ...]) -> list[tuple[str, str]]:
    """`(name, identity)` per source, which is how the registry keys them."""
    return [(source.name, _identity_of(source)) for source in sources]


# ---------------------------------------------------------------------------
# Defaults: nothing is watched until an operator says so
# ---------------------------------------------------------------------------


def test_free_board_feeds_are_on_by_default() -> None:
    """Free, keyless feeds work with no environment variables at all."""
    settings = Settings(_env_file=None, llm={"models": MODEL_ROLES})

    assert settings.sources.remotive.enabled is True
    assert settings.sources.arbeitnow.enabled is True
    assert settings.sources.remoteok.enabled is True
    assert sorted(source.name for source in build_configured_sources(settings)) == [
        "arbeitnow",
        "bayt",
        "himalayas",
        "remoteok",
        "remotive",
        "weworkremotely",
        "wuzzuf",
    ]


def test_every_board_source_is_off_by_default() -> None:
    """The empty default, so a deployment watches nothing it never named.

    The board lists are empty and both board-wide switches are off, so
    `build_configured_sources` returns nothing and no company's board is
    invented on a deployment's behalf.
    """
    settings = _settings()

    assert settings.sources.ashby.boards == ()
    assert settings.sources.lever.companies == ()
    assert settings.sources.bamboohr.tenants == ()
    assert settings.sources.teamtailor.boards == ()
    assert build_configured_sources(settings) == ()


def test_the_api_registers_nothing_when_nothing_is_configured() -> None:
    """The unconfigured state is the one `create_app` has always started in.

    An empty tuple leaves the slot `None` rather than an empty registry,
    because the rest of the app reads an absent registry as "no sources".
    """
    # Imported here rather than at module scope, the way both roots' own
    # callers import them: every router and the whole DB layer comes with
    # them, and this file needs them for two tests.
    from app.interfaces.api.app import create_app

    app = create_app(_settings())

    assert app.state.sources is None


def test_a_board_wide_feed_is_switched_on_by_its_own_setting() -> None:
    """One switch each, and one source each: the switch is the whole config."""
    remotive = _settings(sources={"remotive": {"enabled": True}})
    arbeitnow = _settings(sources={"arbeitnow": {"enabled": True}})

    built = build_configured_sources(remotive)
    assert [source.name for source in built] == ["remotive"]
    # The board-wide feeds are not board-scoped, so they are registered
    # under their kind alone — no identity is invented for a feed that
    # has no board to name.
    assert isinstance(built[0], RemotiveSource)
    assert _identity_of(built[0]) == ""

    assert [source.name for source in build_configured_sources(arbeitnow)] == ["arbeitnow"]

    remoteok = _settings(sources={"remoteok": {"enabled": True}})
    assert [source.name for source in build_configured_sources(remoteok)] == ["remoteok"]


def test_a_blank_or_repeated_list_is_one_board() -> None:
    """The validator, not the builder, is what makes a list mean what it says.

    A blank entry is no board and a repeated one is still one board, so the
    sources built are one per board that survived.
    """
    settings = _settings(
        sources={
            "ashby": {"boards": ["acme", "  ", "", "acme"]},
            "lever": {"companies": ("beta", "beta")},
            "bamboohr": {"tenants": []},
            "teamtailor": {"boards": (" ",)},
        }
    )

    built = build_configured_sources(settings)

    assert _registrations(built) == [("ashby", "acme"), ("lever", "beta")]


def test_a_board_list_reads_both_documented_forms() -> None:
    """The JSON array and the comma-separated list are the same deployment.

    Both arrive as one raw string, which is what an operator types into an
    env file; `NoDecode` is what stops pydantic-settings from JSON-decoding
    the string before the board-token validator can read either form.
    """
    ashby = _settings(sources={"ashby": {"boards": '["beta", "acme", "beta"]'}})
    lever = _settings(sources={"lever": {"companies": "beta, acme ,,beta"}})

    assert _registrations(build_configured_sources(ashby)) == [
        ("ashby", "beta"),
        ("ashby", "acme"),
    ]
    assert _registrations(build_configured_sources(lever)) == [
        ("lever", "beta"),
        ("lever", "acme"),
    ]


def test_the_environment_is_where_an_operator_types_a_board_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`APP_SOURCES__<KIND>__<LIST>` is the documented key, read from the env."""
    monkeypatch.setenv("APP_SOURCES__ASHBY__BOARDS", "beta, acme ,,beta")
    monkeypatch.setenv("APP_SOURCES__BAMBOOHR__TENANTS", '["beta", "acme", "beta"]')
    settings = _settings()

    assert settings.sources.ashby.boards == ("beta", "acme")
    assert settings.sources.bamboohr.tenants == ("beta", "acme")

    assert _registrations(build_configured_sources(settings)) == [
        ("ashby", "beta"),
        ("ashby", "acme"),
        ("bamboohr", "beta"),
        ("bamboohr", "acme"),
    ]


# ---------------------------------------------------------------------------
# Identity: every listed board is its own registration
# ---------------------------------------------------------------------------


def test_every_configured_board_registers_as_its_own_source() -> None:
    """Each listed board is a registration, not a duplicate of the first.

    `SourceRegistry` keys a registration on `(name, identity)` and the
    allow-list matches the *kind*, so two Ashby boards are two
    registrations behind one `ashby` entry. The identity is the board and
    `name` stays the kind `RawJob.source` and the rest of the domain read.
    """
    configured = _configured()

    built = build_configured_sources(configured)
    assert len(built) == len(ALL_KINDS) + 2  # the two board-wide feeds
    assert _registrations(built[: len(ALL_KINDS)]) == list(ALL_KINDS)

    registry = build_source_registry(configured, job_sources=built)
    registered = registry.job_sources()

    assert len(registered) == len(ALL_KINDS) + 2
    assert _registrations(registered[: len(ALL_KINDS)]) == list(ALL_KINDS)
    # Nothing was skipped, so nothing was logged about a duplicate either.
    assert registry.get_job_source("ashby") is registered[0]
    assert registry.get_job_source("ashby", identity="beta") is registered[1]
    assert registry.get_job_source("teamtailor", identity="beta") is registered[7]
    assert registry.get_job_source("remotive") is registered[8]
    assert registry.get_job_source("arbeitnow") is registered[9]


def test_the_greenhouse_path_is_untouched_beside_the_new_one() -> None:
    """One board of each kind side by side, on the same registration list.

    Greenhouse reports its own identity, which is why it is the shape the
    four new board lists are matched to; a board of a new kind next to one
    of it must register the same way.
    """
    mixed = _settings(
        sources={"greenhouse": {"boards": ["acme"]}, "ashby": {"boards": ["acme", "beta"]}}
    )

    built = build_configured_sources(mixed)

    assert _registrations(built) == [("greenhouse", "acme"), ("ashby", "acme"), ("ashby", "beta")]
    assert len(build_source_registry(mixed, job_sources=built).job_sources()) == 3


async def test_every_registered_board_is_ready_to_search() -> None:
    """A registration that answers "not configured" would be a dead source.

    Read back through the registry's own port call, no network: a board
    source is configured when its board slug is not blank.
    """
    configured = _configured()

    registry = build_source_registry(configured, job_sources=build_configured_sources(configured))

    assert len(await registry.configured_sources()) == len(ALL_KINDS) + 2


# ---------------------------------------------------------------------------
# The compliance gate: a kind nobody listed is refused for every board
# ---------------------------------------------------------------------------


def test_a_kind_the_policy_refuses_registers_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Default-deny, across the whole configured set rather than one builder.

    An empty allow-list refuses every kind, and the gate answers about the
    kind: no board of a refused kind gets in behind the others. The refusal
    is logged with the source's name and nothing else — no board token,
    which is what would turn a log line into a leak — and the process still
    builds, because an app that starts with no sources is the honest state
    for a policy that forbids every configured kind.
    """
    refused = _configured(compliance={"allowed_sources": ()})

    with caplog.at_level(logging.WARNING, logger="app.infrastructure.composition"):
        registry = build_source_registry(refused, job_sources=build_configured_sources(refused))

    assert list(registry.job_sources()) == []
    assert caplog.text.count("compliance policy refuses") == len(ALL_KINDS) + 2
    # Every board is refused, not just the first: the gate answers about the
    # kind, so no board of a forbidden kind gets in behind the others.
    assert [getattr(record, "source", None) for record in caplog.records] == [
        "ashby",
        "ashby",
        "lever",
        "lever",
        "bamboohr",
        "bamboohr",
        "teamtailor",
        "teamtailor",
        "remotive",
        "arbeitnow",
    ]
    # The kind is named; the boards and the URLs never are.
    assert "acme" not in caplog.text and "beta" not in caplog.text
    assert "https://" not in caplog.text
    assert "remotive.com" not in caplog.text


def test_one_allowed_kind_still_registers_every_board_of_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The allow-list names kinds, so one entry covers a whole board list."""
    configured = _configured(compliance={"allowed_sources": ("teamtailor",)})

    with caplog.at_level(logging.WARNING, logger="app.infrastructure.composition"):
        registry = build_source_registry(
            configured, job_sources=build_configured_sources(configured)
        )

    assert _registrations(registry.job_sources()) == list(ALL_KINDS[-2:])
    assert "teamtailor" not in caplog.text  # it was not refused
    assert "acme" not in caplog.text


# ---------------------------------------------------------------------------
# Parity: one configured list, two composition roots, the same boards
# ---------------------------------------------------------------------------


def test_both_composition_roots_see_every_configured_source() -> None:
    """The API's `create_app` state and the worker's `build_runtime`.

    Both flatten the same `build_configured_sources` through the same
    `build_source_registry`, so a scheduled discovery run searches every
    board a `POST /api/search` would. Two implementations of this wiring
    are exactly the defect the shared builder exists to prevent, so the
    roots are read side by side and compared registration by
    registration rather than by a count.
    """
    from app.interfaces.api.app import create_app
    from app.workers.runtime import build_runtime

    configured = _configured()

    app = create_app(configured)
    worker = build_runtime(configured)

    assert app.state.sources is not None
    api = _registrations(app.state.sources.job_sources())
    assert api == [*ALL_KINDS, ("remotive", ""), ("arbeitnow", "")]
    assert _registrations(worker.sources) == api


def test_the_worker_runtime_is_left_where_it_was() -> None:
    """Building a runtime must not install the process-wide singleton.

    `build_runtime` neither reads nor writes the module global, so a
    runtime another test installed is untouched; the parity test calls it
    directly, which is only safe while that holds.
    """
    from app.workers import runtime as worker_runtime
    from app.workers.runtime import build_runtime

    configured = _configured()
    before = worker_runtime._runtime

    build_runtime(configured)

    assert worker_runtime._runtime is before


# ---------------------------------------------------------------------------
# The LinkedIn opt-in: off means absent, on means one SEARCH registration
# ---------------------------------------------------------------------------


def test_the_linkedin_source_is_off_until_credentials_are_supplied() -> None:
    """No credentials, no source: nothing LinkedIn is built, let alone watched."""
    from app.infrastructure.composition import build_linkedin_source, linkedin_credentials

    settings = _settings()

    assert linkedin_credentials(settings) is None
    assert build_linkedin_source(settings) is None
    assert build_configured_sources(settings) == ()


def test_a_sources_toggle_alone_is_not_the_opt_in(tmp_path: Any) -> None:
    """Pacing knobs under `sources.linkedin` tune a source that does not
    exist until credentials say so: configuration is not consent."""
    from app.infrastructure.composition import build_linkedin_source

    settings = _settings(sources={"linkedin": {"profile_dir": str(tmp_path)}})

    assert build_linkedin_source(settings) is None


def test_the_kill_switch_keeps_a_credentialed_source_off(tmp_path: Any) -> None:
    """`enabled = false` keeps credentials on disk but builds no source."""
    from app.infrastructure.composition import build_linkedin_source, linkedin_credentials

    settings = _settings(
        sources={
            "linkedin": {
                "profile_dir": str(tmp_path),
                "email": "me@example.com",
                "password": "secret",
                "enabled": False,
            }
        },
    )

    assert linkedin_credentials(settings) is None
    assert build_linkedin_source(settings) is None


def test_supplying_credentials_registers_one_linkedin_source_for_search(
    tmp_path: Any,
) -> None:
    """Supplying credentials is the opt-in: the source is built and the
    spec §11 gate admits it for SEARCH - the one mode that decision opens."""
    from app.infrastructure.composition import (
        build_linkedin_source,
        build_source_registry,
        linkedin_credentials,
    )

    settings = _settings(
        sources={
            "linkedin": {
                "profile_dir": str(tmp_path),
                "email": "me@example.com",
                "password": "secret",
            }
        },
    )

    assert linkedin_credentials(settings) == ("me@example.com", "secret")
    source = build_linkedin_source(settings)
    assert source is not None
    assert source.name == "linkedin"

    registry = build_source_registry(settings, job_sources=[source])
    assert registry.get_job_source("linkedin") is source
    assert ("linkedin", "") in _registrations(registry.job_sources())


def test_workable_accounts_are_registered_under_their_own_identity() -> None:
    """Two accounts of one kind are two sources, as with every board kind."""
    settings = _settings(
        sources={"workable": {"accounts": ("gramian", "other", "gramian")}},
    )

    sources = build_configured_sources(settings)

    assert _registrations(sources) == [("workable", "gramian"), ("workable", "other")]


def test_discovered_boards_join_the_named_ones_once(tmp_path) -> None:
    import json

    path = tmp_path / "boards.json"
    path.write_text(
        json.dumps(
            {"boards": {"ashby": ["acme", "newco"], "lever": ["leverco"], "greenhouse": ["ghco"]}}
        )
    )
    settings = _settings(
        sources={"ashby": {"boards": ["acme"]}, "discovered_boards_file": str(path)}
    )

    sources = build_configured_sources(settings)
    names = [pair for pair in _registrations(sources) if pair[0] == "ashby"]

    assert names == [("ashby", "acme"), ("ashby", "newco")]
    assert {s.name for s in sources} >= {"ashby", "lever", "greenhouse"}
    assert len(sources) == 4


def test_without_a_boards_file_only_the_named_boards_are_read() -> None:
    settings = _settings(sources={"ashby": {"boards": ["acme"]}})

    assert [s.name for s in build_configured_sources(settings)] == ["ashby"]


def test_small_ats_boards_register_from_settings_and_the_discovered_file(tmp_path) -> None:
    import json

    path = tmp_path / "boards.json"
    path.write_text(
        json.dumps({"boards": {"breezy": ["almentor", "almentor"], "smartrecruiters": ["Visa"]}})
    )
    settings = _settings(
        sources={
            "recruitee": {"boards": ["hostaway"]},
            "personio": {"boards": ["personio"]},
            "discovered_boards_file": str(path),
        }
    )

    registered = _registrations(build_configured_sources(settings))

    assert registered == [
        ("recruitee", "hostaway"),
        ("breezy", "almentor"),
        ("personio", "personio"),
        ("smartrecruiters", "Visa"),
    ]
