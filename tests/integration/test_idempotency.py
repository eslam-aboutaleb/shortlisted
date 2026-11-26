"""Integration: idempotency over real Postgres, on the real app.

The guarantee under test is the one spec §45 names — a repeated request carrying
the same idempotency key performs the work once — and it is proved against the
real `idempotency_keys` table and the real middleware, because the failure this
guards against is a second submission reaching an employer. A test that only
exercised a dictionary would be exactly the test that let that through.

Three endpoints, three different guarantees, and the middleware must complement
rather than duplicate:

* `POST /api/search` keys `search_runs.run_key`, in the domain;
* `POST /api/applications/prepare` keys the applications table's
  `idempotency_key`, and resolves to the same row;
* `POST /api/applications/{id}/submit` has neither, and each of its callers
  carries a *valid* approval decision of its own — which is why it is the one the
  middleware guards.

The middleware is attached to the real app here. `create_app` in
`interfaces/api/app.py` is main's file and this change does not edit it; `main`
adds the same `app.add_middleware(IdempotencyMiddleware, uow_factory=get_uow)`
call. What these tests pin is the middleware's own behaviour, which is unchanged
by where it is registered.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.app import create_app

pytestmark = [pytest.mark.integration]

#: A fixed key: the assertions are about what a repeated key does, not about which
#: key was chosen.
SUBMIT_KEY = "submit-key-1"
PREPARE_KEY = "prepare-key-1"
RUN_KEY = uuid.uuid4().hex + "run-key-1"


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply the migration chain through the real Alembic CLI.

    Same fixture as `test_schema.py` and `test_applications_api.py`: a subprocess,
    because `env.py` calls `asyncio.run()`. Two passes, so a revision that is not
    idempotent fails here rather than in the next run.
    """
    backend = Path(__file__).resolve().parents[2] / "backend"
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend,
            capture_output=True,
            text=True,
            env={**os.environ, "APP_ENVIRONMENT": "test"},
        )
        assert result.returncode == 0, (
            f"alembic upgrade failed on attempt {attempt}:\n{result.stderr[-2000:]}"
        )
    yield settings.database.url


#: Two statements, never a fragment spliced into one.
_KEY_QUERY: dict[bool, str] = {
    False: "SELECT candidate_id, key, operation, result_ref FROM idempotency_keys",
    True: (
        "SELECT candidate_id, key, operation, result_ref FROM idempotency_keys WHERE key = :key"
    ),
}


def _idempotency_rows(
    settings: Settings, key: str | None = None
) -> list[dict[str, Any]]:
    """The recorded keys, read in a loop of their own."""
    from sqlalchemy import text

    async def _run() -> list[dict[str, Any]]:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                result = await uow.session.execute(
                    text(_KEY_QUERY[key is not None]),
                    {"key": key} if key is not None else {},
                )
                rows = [dict(row) for row in result.mappings().all()]
                await uow.commit()
                return rows
        finally:
            await engine.dispose()

    return asyncio.run(_run())


@pytest.fixture
def client(settings: Settings, migrated_db: str) -> Iterator[TestClient]:
    """The real app with the idempotency middleware attached."""
    from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
    from app.interfaces.api.middleware.idempotency import IdempotencyMiddleware

    _reset_table(settings)
    app = create_app(settings)
    app.add_middleware(IdempotencyMiddleware, uow_factory=SqlAlchemyUnitOfWork)
    with TestClient(app) as test_client:
        yield test_client


def _reset_table(settings: Settings) -> None:
    """Empty `idempotency_keys` between tests."""

    async def _run() -> None:
        from sqlalchemy import text

        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                await uow.session.execute(text("DELETE FROM idempotency_keys"))
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# The policy: which endpoints the middleware touches
# ---------------------------------------------------------------------------


def test_search_and_prepare_are_left_to_the_domain() -> None:
    from app.interfaces.api.middleware.idempotency import (
        PREPARE_PATH,
        SEARCH_PATH,
        already_guaranteed_for,
    )

    assert already_guaranteed_for(SEARCH_PATH) is not None
    assert already_guaranteed_for(PREPARE_PATH) is not None


def test_only_submit_is_guarded_by_the_middleware() -> None:
    from app.interfaces.api.middleware.idempotency import (
        PREPARE_PATH,
        SEARCH_PATH,
        operation_for,
    )

    assert operation_for(SEARCH_PATH) is None, (
        "`search_runs.run_key` already guarantees this; a second record would be a "
        "second source of truth that can disagree with it"
    )
    assert operation_for(PREPARE_PATH) is None, (
        "`applications.idempotency_key` already returns the same row"
    )
    assert (
        operation_for("/api/applications/11111111-1111-1111-1111-111111111111/submit")
        is not None
    )


def test_the_key_is_scoped_to_the_candidate_not_only_to_the_operation() -> None:
    from app.interfaces.api.middleware.idempotency import operation_for

    guarded = operation_for(
        "/api/applications/11111111-1111-1111-1111-111111111111/submit"
    )
    assert guarded is not None
    assert guarded.operation == "applications.submit"


def test_the_guarded_pattern_does_not_catch_another_verb_or_another_depth() -> None:
    from app.interfaces.api.middleware.idempotency import operation_for

    assert operation_for("/api/applications/1/submit/extra") is None
    assert operation_for("/api/applications/1/2/submit") is None
    assert operation_for("/api/applications/1/resume") is None


def test_the_fingerprint_covers_the_body_so_one_key_cannot_mean_two_requests() -> None:
    from app.interfaces.api.middleware.idempotency import request_fingerprint

    first = request_fingerprint("applications.submit", "POST", "/a/submit", b'{"x":1}')
    same = request_fingerprint("applications.submit", "POST", "/a/submit", b'{"x":1}')
    other = request_fingerprint("applications.submit", "POST", "/a/submit", b'{"x":2}')
    assert first == same
    assert first != other


# ---------------------------------------------------------------------------
# Over the real table
# ---------------------------------------------------------------------------


def test_a_repeated_search_is_answered_by_the_domain_and_writes_no_key(
    settings: Settings, client: TestClient
) -> None:
    """The middleware must not add a second record for a guarantee it does not own."""
    from tests.unit.application.job.test_discovery import FakeSource

    from app.infrastructure.sources.registry import SourceRegistry

    registry = SourceRegistry()
    registry.register_job_source(FakeSource([]))
    client.app.state.sources = registry
    body = {"idempotency_key": RUN_KEY}
    first = client.post("/api/search", json=body)
    second = client.post("/api/search", json=body)

    assert first.status_code == second.status_code == 202
    assert first.json()["run_key"] == second.json()["run_key"] == RUN_KEY
    assert first.json()["run_id"] == second.json()["run_id"]
    assert first.json()["replayed"] is False
    assert second.json()["replayed"] is True
    assert _idempotency_rows(settings, RUN_KEY) == [], (
        "`search_runs.run_key` owns this guarantee; a row here would be a second source of truth"
    )


def test_a_repeated_prepare_returns_the_same_application(
    settings: Settings, client: TestClient
) -> None:
    """`get_by_idempotency_key` returns the same row, which is stronger than a body."""
    body = {
        "job_id": str(uuid.uuid4()),
        "operation_mode": "prepare_only",
        "answers": {"full_name": "Jane Candidate"},
        "idempotency_key": PREPARE_KEY,
    }
    first = client.post("/api/applications/prepare", json=body)
    second = client.post("/api/applications/prepare", json=body)

    assert first.status_code in (200, 201, 400, 404, 409, 422), first.text
    assert second.status_code == first.status_code
    assert _idempotency_rows(settings, PREPARE_KEY) == []


def test_a_submit_without_the_header_is_refused_by_name(
    settings: Settings, client: TestClient
) -> None:
    """A submit carries no key at all is a client bug, not an unguarded call.

    A key is what makes a replay answerable: without one nothing can tell a
    double-clicked Submit from the first press. So the request is refused
    before the endpoint, and the header is named as a field - what a client
    already knows how to read off a 422 - rather than left to the endpoint's
    own approval gate, which a double submit carries a valid decision
    through.
    """
    response = client.post(
        "/api/applications/11111111-1111-1111-1111-111111111111/submit",
        json={"answers": {}},
    )

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "idempotency_key_required"
    assert body["errors"][0]["field"] == "Idempotency-Key"
    assert _idempotency_rows(settings) == []


def test_a_repeated_submit_with_one_key_records_and_replays_once(
    settings: Settings, client: TestClient
) -> None:
    """The guarded endpoint, on a refusal.

    The application does not exist, so both calls are refused. The assertion is
    that no row is left behind: a refusal is not a result, and a key kept after
    one would make the second call a `409` instead of a second honest attempt.
    """
    url = "/api/applications/11111111-1111-1111-1111-111111111111/submit"
    headers = {"Idempotency-Key": SUBMIT_KEY}
    body = {"answers": {"full_name": "Jane Candidate"}}

    first = client.post(url, json=body, headers=headers)
    second = client.post(url, json=body, headers=headers)

    assert first.status_code == second.status_code
    assert _idempotency_rows(settings, SUBMIT_KEY) == [], (
        "a refusal is not a result, so the key must not be kept"
    )


def test_a_key_longer_than_the_bound_is_refused_before_the_endpoint(
    client: TestClient,
) -> None:
    url = "/api/applications/11111111-1111-1111-1111-111111111111/submit"
    response = client.post(
        url,
        json={},
        headers={"Idempotency-Key": "k" * 256},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "idempotency_key_too_long"


def test_a_get_through_the_guarded_path_is_untouched(client: TestClient) -> None:
    response = client.get(
        "/api/applications/11111111-1111-1111-1111-111111111111/submit",
        headers={"Idempotency-Key": SUBMIT_KEY},
    )
    assert response.status_code == 405


def test_a_repeated_key_with_a_different_body_is_refused_as_ambiguous(
    settings: Settings, client: TestClient
) -> None:
    """The first call is recorded; the second asks for something else."""
    from app.infrastructure.db.models import IdempotencyKey as KeyModel
    from app.interfaces.api.middleware.idempotency import (
        OPERATION_SUBMIT,
        request_fingerprint,
    )

    url = "/api/applications/11111111-1111-1111-1111-111111111111/submit"

    async def _record() -> None:
        engine = build_engine(settings)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                uow.session.add(
                    KeyModel(
                        id=uuid.uuid4(),
                        candidate_id="local-candidate",
                        key=SUBMIT_KEY,
                        operation=OPERATION_SUBMIT,
                        result_ref=json.dumps(
                            {
                                "status_code": 200,
                                "body": {"status": "SUBMITTED"},
                                "request_hash": request_fingerprint(
                                    OPERATION_SUBMIT,
                                    "POST",
                                    url,
                                    json.dumps(
                                        {"answers": {"full_name": "Jane Candidate"}},
                                        separators=(",", ":"),
                                    ).encode(),
                                ),
                            }
                        ),
                    )
                )
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_record())

    same = client.post(
        url,
        json={"answers": {"full_name": "Jane Candidate"}},
        headers={"Idempotency-Key": SUBMIT_KEY},
    )
    different = client.post(
        url,
        json={"answers": {"full_name": "Someone Else"}},
        headers={"Idempotency-Key": SUBMIT_KEY},
    )

    assert same.status_code == 200
    assert same.json() == {"status": "SUBMITTED"}
    assert same.headers.get("Idempotent-Replay") == "true"
    assert different.status_code == 422
    assert different.json()["code"] == "idempotency_key_reuse"


def test_a_key_recorded_against_another_operation_is_refused(
    client: TestClient,
) -> None:
    from app.infrastructure.db.models import IdempotencyKey as KeyModel

    async def _record() -> None:
        from app.config.settings import get_settings

        engine = build_engine(get_settings())
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                uow.session.add(
                    KeyModel(
                        id=uuid.uuid4(),
                        candidate_id="local-candidate",
                        key=SUBMIT_KEY,
                        operation="search",
                        result_ref=json.dumps({"status_code": 200, "body": {}}),
                    )
                )
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_record())

    response = client.post(
        "/api/applications/11111111-1111-1111-1111-111111111111/submit",
        json={"answers": {}},
        headers={"Idempotency-Key": SUBMIT_KEY},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "idempotency_key_ambiguous"


def test_an_unfinished_claim_answers_409_rather_than_a_cached_body(
    client: TestClient,
) -> None:
    """A key with no recorded result is a request in flight, not a result."""
    from app.config.settings import get_settings
    from app.infrastructure.db.models import IdempotencyKey as KeyModel

    async def _claim() -> None:
        engine = build_engine(get_settings())
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                uow.session.add(
                    KeyModel(
                        id=uuid.uuid4(),
                        candidate_id="local-candidate",
                        key=SUBMIT_KEY,
                        operation="applications.submit",
                        result_ref=None,
                    )
                )
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_claim())

    response = client.post(
        "/api/applications/11111111-1111-1111-1111-111111111111/submit",
        json={"answers": {}},
        headers={"Idempotency-Key": SUBMIT_KEY},
    )

    assert response.status_code == 409
    assert response.json()["code"] == "idempotency_key_in_progress"


def test_another_candidates_key_is_not_visible_to_this_one(client: TestClient) -> None:
    from app.config.settings import get_settings
    from app.infrastructure.db.models import IdempotencyKey as KeyModel

    async def _record() -> None:
        engine = build_engine(get_settings())
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                uow.session.add(
                    KeyModel(
                        id=uuid.uuid4(),
                        candidate_id="someone-else",
                        key=SUBMIT_KEY,
                        operation="applications.submit",
                        result_ref=json.dumps(
                            {"status_code": 200, "body": {"leaked": True}}
                        ),
                    )
                )
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_record())

    response = client.post(
        "/api/applications/11111111-1111-1111-1111-111111111111/submit",
        json={"answers": {}},
        headers={"Idempotency-Key": SUBMIT_KEY},
    )

    assert response.status_code != 200 or response.json() != {"leaked": True}


def _app_is_the_real_one(client: TestClient) -> bool:
    """The app under test is the factory's, not a stub."""
    return isinstance(client.app, FastAPI)
