"""Board identity for a source that cannot describe its own board.

`JobSource` declares `name` — the kind — and nothing else, so which
board of that kind an adapter watches is wiring. A source *may*
answer with a public `identity` attribute (`GreenhouseSource`
reports its board token) and `build_source_registry` reads it, which
is what lets a deployment's whole board list register. A source that
cannot answer is registered by a caller that states the identity
itself.

The four board-scoped builders shipped beside Greenhouse — Ashby,
Lever, BambooHR and Teamtailor — hold their board in a private
attribute with no public accessor and are outside this change's
boundary, so the composition-root path still collapses them to one
registration per kind. No production composition root wires them (no
settings list names their boards), so nothing collapses today. This
suite pins both halves of that rather than assuming either away.
"""

from __future__ import annotations

import httpx
import pytest

from app.config.settings import Settings
from app.domain.ports import JobSource
from app.infrastructure.composition import (
    build_ashby_sources,
    build_bamboohr_sources,
    build_lever_sources,
    build_source_registry,
    build_teamtailor_sources,
)
from app.infrastructure.sources.registry import SourceRegistry

pytestmark = pytest.mark.unit

#: Model roles `LLMSettings` requires before any `Settings` can be built.
MODEL_ROLES = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

#: The four board-scoped builders, two boards each. The keyword is part of the
#: table because the builders disagree on the word for a board: a slug, a
#: company handle, a tenant.
_BUILDERS = (
    ("ashby", build_ashby_sources, "boards", ("acme", "beta")),
    ("lever", build_lever_sources, "companies", ("acme", "beta")),
    ("bamboohr", build_bamboohr_sources, "tenants", ("acme", "beta")),
    ("teamtailor", build_teamtailor_sources, "boards", ("acme", "beta")),
)


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, llm={"models": MODEL_ROLES}, **overrides)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200))
    )


def _board_scoped_sources(settings: Settings) -> tuple[tuple[JobSource, str], ...]:
    """Every source the four builders make, each paired with the board it watches."""
    pairs: list[tuple[JobSource, str]] = []
    for _kind, builder, keyword, boards in _BUILDERS:
        for board in boards:
            pairs.extend(
                (source, board)
                for source in builder(settings, client=_client(), **{keyword: [board]})
            )
    return tuple(pairs)


def test_a_caller_stated_identity_registers_one_source_per_board() -> None:
    """The path a source that cannot describe its own board is registered by.

    Two boards of a kind whose adapter answers with no `identity`
    are still two registrations: the caller holds the board, so the
    caller states it. No adapter is edited for this to work, which
    is why it is the path any wiring of those four builders takes.
    """
    settings = _settings()
    built = _board_scoped_sources(settings)
    registry = SourceRegistry()
    for source, board in built:
        registry.register_job_source(source, identity=board)

    assert len(built) == 8
    assert list(registry.job_sources()) == [source for source, _board in built]
    # Two boards of one kind, each reachable on its own.
    assert registry.get_job_source("ashby", identity="acme") is built[0][0]
    assert registry.get_job_source("ashby", identity="beta") is built[1][0]
    assert registry.get_job_source("teamtailor") is built[6][0]


def test_the_composition_root_still_collapses_a_kind_that_describes_no_identity() -> (
    None
):
    """The known gap, pinned so it cannot be assumed away.

    `build_source_registry` reads the identity off the source, and
    these four adapters publish none, so two boards of one kind
    register one source and the second is the logged skip it always
    was. Greenhouse does not behave this way; these four do, until
    their adapters — which this change may not touch — can answer.
    """
    settings = _settings()
    built = _board_scoped_sources(settings)

    registry = build_source_registry(
        settings, job_sources=tuple(source for source, _ in built)
    )

    assert [source.name for source in registry.job_sources()] == [
        "ashby",
        "lever",
        "bamboohr",
        "teamtailor",
    ]
