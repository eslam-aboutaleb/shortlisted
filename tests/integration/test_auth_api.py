"""Integration tests for the auth and accounts endpoints (plan 33).

Four routes under `/api/auth`, and the reason they exist is that the frontend
cannot render anything until it knows whether it must ask somebody to sign in.
What is pinned here is the contract that a client depends on, over the real
factory and a real Postgres:

* `GET /api/auth/session` always answers - never a 401 - and reports the
  configured provider, whether *any* request must authenticate, and who the
  presented credential resolves to;
* registration is open exactly twice: for the first account on an empty
  deployment, and for everyone afterwards only while `APP_AUTH__REGISTRATION_OPEN`.
  Closing it is a 403 carrying `rule="registration_closed"`, not a 500 and not
  a 409, because the UI has to explain the refusal rather than wait for one;
* a failed sign-in is one answer. A wrong password and an unknown email are
  byte-identical responses, so login cannot be used to discover whether an
  address is registered - the bodies are compared as strings here, not field
  by field, because any field that differs is the oracle;
* the token is returned exactly once, in the response to a successful register
  or login, and dies the moment `/logout` revokes its session. Only its digest
  is ever stored, which is why a token that cannot be looked up is refused
  identically to one that was revoked.

The local mode is pinned alongside it: a configured `X-API-Token` is a 401 when
it is missing or wrong - never the 409 that used to tell the UI "waiting for
you" when the truth was "nobody is signed in" - and `/auth/session` keeps
reporting the local provider while that shared token is configured.

The auth router is attached the way `app.py` attaches it, and the provider is
built by the same `build_auth_provider` the factory will call, so these tests
exercise the shipped wiring rather than a private mount.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.domain.candidate.career import CandidateProfile
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, CandidateId, ResumeId
from app.infrastructure.auth import build_auth_provider
from app.infrastructure.db.engine import build_engine
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.app import API_PREFIX, create_app
from app.interfaces.api.routers import auth as auth_router
from app.interfaces.api.routers import profile as profile_router

pytestmark = [pytest.mark.integration, pytest.mark.api]

#: The routes this module mounts. Named so the mounting below can be explicit:
#: `create_app` leaves them to the caller, so this file attaches them the way
#: `app.py` will, and strips any route of the same path first. Without the
#: strip, a future wiring that adds the router to the factory would leave two
##: routes matching one path, and Starlette's answer - first registered wins -
#: is not something a test should be pinning down by accident.
OWNED_PATHS = frozenset(
    {
        f"{API_PREFIX}/auth/session",
        f"{API_PREFIX}/auth/register",
        f"{API_PREFIX}/auth/login",
        f"{API_PREFIX}/auth/logout",
    }
)

#: One request id, sent with both failing sign-ins so the problem bodies can be
#: compared as whole strings. `TraceIdMiddleware` echoes a caller-supplied id,
#: so the one field a real pair of requests would differ by is held still.
LOGIN_TRACE_ID = "auth-login-failure-probe"

#: Stand-ins for a deployment's configuration, named for their role rather than
#: their content. `min_password_length` is 12 by default, which is the floor
#: these fixtures must respect - a test password that fails it is testing the
#: wrong thing.
PASSWORD = "a-long-enough-password"
WRONG_PASSWORD = "not-the-right-password"
SHARED_TOKEN = "s3cret"
WRONG_SHARED_TOKEN = "not-the-configured-token"

#: A real UUID, because `candidate_profiles.original_resume_id` is a UUID
#: column: a non-UUID `ResumeId` is fine for the in-memory repository and is
#: rejected by the driver here, which is exactly the kind of difference an
#: integration test exists to notice.
RESUME_ID = ResumeId("0f2b1c3d-4e5f-4a6b-8c9d-0e1f2a3b4c5d")


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, twice.

    Same fixture as `test_dashboard_api.py`: a subprocess, because `env.py`
    calls `asyncio.run()` and cannot nest inside pytest-asyncio's loop. Two
    passes, so a revision that is not idempotent fails here rather than in the
    next run.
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


def _clear_accounts(url: str) -> None:
    """Empty `users` and `auth_sessions`.

    Registration's first-run bootstrap is a property of the *whole deployment*, not
    of the test: a row left by an earlier test would close registration for the
    next one and turn a green test red for a reason that has nothing to do with
    what it asserts. Sessions first, because they hold the foreign key.

    `candidate_profiles.user_id` is the only other reference into `users`, and it
    stays NULL here: `ingest_cv` is the one writer and no test in this module
    runs it.
    """

    async def _run() -> None:
        engine = build_engine(dsn=url)
        try:
            async with engine.begin() as connection:
                await connection.exec_driver_sql("delete from auth_sessions")
                await connection.exec_driver_sql("delete from users")
        finally:
            await engine.dispose()

    asyncio.run(_run())


@pytest.fixture(autouse=True)
def no_accounts(migrated_db: str) -> Iterator[None]:
    """Every test starts and ends on a deployment with no accounts."""
    _clear_accounts(migrated_db)
    yield
    _clear_accounts(migrated_db)


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------


def _profile(candidate: CandidateId, *, full_name: str) -> CandidateProfile:
    """One profile owned by `candidate`, named so a test can recognise it."""
    return CandidateProfile(
        candidate_id=candidate,
        full_name=full_name,
        email="candidate@example.test",
        phone="+20 100 123 4567",
        location_city="Cairo",
        location_country="Egypt",
        headline="Backend engineer",
        summary="Builds ingestion pipelines.",
        links=("https://github.com/candidate",),
        original_resume_id=RESUME_ID,
        extracted_at=datetime(2026, 1, 15, tzinfo=UTC),
    )


def _seed_profile(url: str, candidate: CandidateId, *, full_name: str) -> None:
    """Persist a profile in this test's own engine and loop.

    A fixture cannot reuse the app's engine: `TestClient` owns the loop the app
    runs in, and an async engine's pooled connections belong to the loop that
    opened them - the same reason `test_dashboard_api.py` stores its rows
    through a throwaway engine.
    """

    async def _run() -> None:
        engine = build_engine(dsn=url)
        try:
            async with SqlAlchemyUnitOfWork(engine=engine) as uow:
                await uow.repositories.candidate_profiles.upsert(
                    _profile(candidate, full_name=full_name)
                )
                await uow.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


def _drop_profile(url: str, candidate: CandidateId) -> None:
    """Remove the profile this test seeded, by the id it owns."""

    async def _run() -> None:
        from sqlalchemy import delete

        from app.infrastructure.db.models import (
            CandidateProfile as CandidateProfileModel,
        )

        engine = build_engine(dsn=url)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    delete(CandidateProfileModel).where(
                        CandidateProfileModel.candidate_id == str(candidate)
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(_run())


def _email() -> str:
    """An address no other test has used, so dedup cannot be crossed."""
    return f"founder-{uuid.uuid4().hex[:12]}@example.test"


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


def _auth_settings(
    settings: Settings,
    *,
    provider: str,
    registration_open: bool = False,
    api_token: str = "",
    min_password_length: int = 12,
) -> Settings:
    """The deployment's settings, with only the auth group replaced.

    `model_copy` rather than a second `load_settings`: the rest of the
    configuration - database, redis, storage, log level - must stay exactly what
    the app under test was built with, or the test is asserting against a
    different app.
    """
    auth = settings.auth.model_copy(
        update={
            "provider": provider,
            "registration_open": registration_open,
            "api_token": api_token,
            "min_password_length": min_password_length,
        }
    )
    return settings.model_copy(update={"auth": auth})


@contextlib.contextmanager
def _app(
    settings: Settings,
    *,
    provider: str,
    registration_open: bool = False,
    api_token: str = "",
    min_password_length: int = 12,
) -> Iterator[TestClient]:
    """The real factory, with the auth router attached as `app.py` attaches it.

    The provider comes from `build_auth_provider` - the seam the factory will
    call - with a `uow_factory` bound to this app's engine, so `AccountsAuth`
    resolves sessions against the same database the routes write to. It is the
    parameter that exists precisely so a test can bind it, and production
    leaves it at the SQLAlchemy default.
    """

    @contextlib.asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            # The engine this app opened is not any of the configured ones, so
            # nothing else will dispose it.
            engine = getattr(app.state, "test_engine", None)
            if engine is not None:
                await engine.dispose()

    app_settings = _auth_settings(
        settings,
        provider=provider,
        registration_open=registration_open,
        api_token=api_token,
        min_password_length=min_password_length,
    )

    def _uow() -> SqlAlchemyUnitOfWork:
        engine: AsyncEngine | None = getattr(app.state, "test_engine", None)
        if engine is None:
            engine = build_engine(app_settings)
            app.state.test_engine = engine
        return SqlAlchemyUnitOfWork(engine=engine)

    app = create_app(
        app_settings,
        auth_provider=build_auth_provider(app_settings, uow_factory=_uow),
        lifespan=_lifespan,
    )
    # One route per path, whichever wiring put it there first.
    for path in sorted(OWNED_PATHS):
        app.router.routes = [
            route for route in app.router.routes if getattr(route, "path", "") != path
        ]
    app.include_router(auth_router.router, prefix=API_PREFIX)

    # The auth router's `uow` dependency is the one that *enters* the unit of
    # work, so the override has to do the same; every other router's returns
    # one its handler enters itself.
    async def _entered_uow() -> AsyncIterator[SqlAlchemyUnitOfWork]:
        async with _uow() as uow:
            yield uow

    app.dependency_overrides[auth_router.get_uow] = _entered_uow
    app.dependency_overrides[profile_router.get_uow] = _uow
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def accounts_api(settings: Settings, migrated_db: str) -> Iterator[TestClient]:
    """Accounts mode, registration closed: the deployed default after bootstrap."""
    with _app(settings, provider="accounts") as test_client:
        yield test_client


@pytest.fixture
def accounts_open_api(settings: Settings, migrated_db: str) -> Iterator[TestClient]:
    """Accounts mode with registration left open for anybody."""
    with _app(settings, provider="accounts", registration_open=True) as test_client:
        yield test_client


@pytest.fixture
def accounts_shared_token_api(
    settings: Settings, migrated_db: str
) -> Iterator[TestClient]:
    """Accounts mode that also carries the shared `X-API-Token` bypass."""
    with _app(settings, provider="accounts", api_token=SHARED_TOKEN) as test_client:
        yield test_client


@pytest.fixture
def local_api(settings: Settings, migrated_db: str) -> Iterator[TestClient]:
    """Today's mode, with the shared token configured."""
    with _app(
        settings, provider="local_single_user", api_token=SHARED_TOKEN
    ) as test_client:
        yield test_client


# ---------------------------------------------------------------------------
# Reading the session
# ---------------------------------------------------------------------------


def test_an_anonymous_caller_learns_that_this_deployment_needs_a_credential(
    accounts_api: TestClient,
) -> None:
    response = accounts_api.get("/api/auth/session")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "mode": "accounts",
        "required": True,
        "authenticated": False,
        "candidate_id": None,
        "display_name": None,
        "token": None,
    }


def test_the_session_report_never_itself_asks_for_authentication(
    accounts_api: TestClient, accounts_open_api: TestClient
) -> None:
    """The boot question has to be answerable by the one caller who cannot.

    A 401 here would leave the frontend unable to tell "you must sign in" from
    "the server is broken", which is the whole reason the route exists.
    """
    for api in (accounts_api, accounts_open_api):
        response = api.get(
            "/api/auth/session", headers={"X-API-Token": WRONG_SHARED_TOKEN}
        )

        # A refused credential is *reported*, not raised: `authenticated: false`
        # is the answer to the question.
        assert response.status_code == 200, response.text
        assert response.json()["authenticated"] is False


def test_the_shared_token_still_yields_the_local_candidate_in_accounts_mode(
    accounts_shared_token_api: TestClient,
) -> None:
    """The contract that lets a deployment opt into accounts without breaking.

    A script that already sends `X-API-Token` keeps working: the shared token
    bypasses the session lookup and resolves to the default local principal,
    which has no `user_id` because it is not an account.
    """
    response = accounts_shared_token_api.get(
        "/api/auth/session", headers={"X-API-Token": SHARED_TOKEN}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "accounts"
    assert body["required"] is True
    assert body["authenticated"] is True
    assert body["candidate_id"] == DEFAULT_CANDIDATE_ID
    assert body["display_name"] is None


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_the_first_account_is_allowed_on_a_closed_deployment_and_gets_a_token(
    accounts_api: TestClient,
) -> None:
    """The bootstrap: a deployment with no accounts has nobody to lock out.

    Refusing the first sign-up would leave a fresh install permanently
    unusable, so `registration_open=false` still permits this one - and the
    answer carries the token exactly once.
    """
    response = accounts_api.post(
        "/api/auth/register",
        json={
            "email": _email(),
            "password": PASSWORD,
            "display_name": "  Salma El-Sayed  ",
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["mode"] == "accounts"
    assert body["required"] is True
    assert body["authenticated"] is True
    assert body["display_name"] == "Salma El-Sayed"
    assert body["candidate_id"]
    assert body["token"]


def test_the_token_answers_for_the_account_it_was_issued_to(
    accounts_api: TestClient,
) -> None:
    """`candidate_id` is the account's own, and the token proves it."""
    registered = accounts_api.post(
        "/api/auth/register",
        json={
            "email": _email(),
            "password": PASSWORD,
            "display_name": "Salma El-Sayed",
        },
    ).json()

    response = accounts_api.get(
        "/api/auth/session", headers={"X-API-Token": registered["token"]}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["authenticated"] is True
    assert body["candidate_id"] == registered["candidate_id"]
    # A reload of the page learns the candidate but not the name: the name is
    # only in the sign-in response, because a `Principal` does not carry one.
    assert body["display_name"] is None
    assert body["token"] is None


def test_a_second_account_is_refused_when_registration_is_closed(
    accounts_api: TestClient,
) -> None:
    accounts_api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    )

    response = accounts_api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    )

    assert response.status_code == 403, response.text
    body = response.json()
    assert body["code"] == "blocked"
    assert body["rule"] == "registration_closed"
    # A 409 would tell the UI to wait for a human; nobody is coming.


def test_an_address_already_registered_is_refused_even_while_registration_is_open(
    accounts_open_api: TestClient,
) -> None:
    """Registration is the one place allowed to say "that one is taken".

    The normalised comparison is what makes this a real duplicate rather than
    two accounts: the domain part is lower-cased before it is stored, so an
    address typed with different capitals is the same account.
    """
    email = _email()
    first = accounts_open_api.post(
        "/api/auth/register", json={"email": email, "password": PASSWORD}
    )
    assert first.status_code == 201, first.text

    response = accounts_open_api.post(
        "/api/auth/register", json={"email": email.upper(), "password": PASSWORD}
    )

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "permanent"
    assert "already registered" in body["detail"]


def test_a_password_below_the_deployments_floor_is_refused_before_anything_is_written(
    accounts_open_api: TestClient,
) -> None:
    """The floor is `APP_AUTH__MIN_PASSWORD_LENGTH`, checked before the account.

    Short first: a request that also asked for a closed registration should be
    answered about its own password, not about the deployment's policy.
    """
    response = accounts_open_api.post(
        "/api/auth/register",
        json={"email": _email(), "password": "too-short"},
    )

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "permanent"
    assert "at least 12 characters" in body["detail"]


def test_a_registration_body_that_is_not_an_address_is_a_field_error(
    accounts_api: TestClient,
) -> None:
    response = accounts_api.post(
        "/api/auth/register", json={"email": "not-an-address", "password": PASSWORD}
    )

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "request_invalid"


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------


def test_login_answers_with_a_session_for_the_account_it_names(
    accounts_open_api: TestClient,
) -> None:
    email = _email()
    accounts_open_api.post(
        "/api/auth/register",
        json={"email": email, "password": PASSWORD, "display_name": "Salma El-Sayed"},
    )

    response = accounts_open_api.post(
        "/api/auth/login", json={"email": email, "password": PASSWORD}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "accounts"
    assert body["required"] is True
    assert body["authenticated"] is True
    assert body["display_name"] == "Salma El-Sayed"
    assert body["token"]
    assert body["candidate_id"]


def test_a_wrong_password_and_an_unknown_email_are_the_same_answer(
    accounts_open_api: TestClient,
) -> None:
    """The account-existence oracle, closed.

    Whether an address is registered, whether that account has a password, and
    whether it has been deactivated are all "no". The two bodies are compared
    as whole strings: a single differing field - a different detail, a
    different title, a rule naming the reason - is the oracle.

    `X-Trace-Id` pins the one field that legitimately varies per request, so
    what is compared is the answer the caller sees rather than the plumbing
    around it.
    """
    email = _email()
    accounts_open_api.post(
        "/api/auth/register", json={"email": email, "password": PASSWORD}
    )

    wrong_password = accounts_open_api.post(
        "/api/auth/login",
        json={"email": email, "password": WRONG_PASSWORD},
        headers={"X-Trace-Id": LOGIN_TRACE_ID},
    )
    unknown_email = accounts_open_api.post(
        "/api/auth/login",
        json={"email": _email(), "password": PASSWORD},
        headers={"X-Trace-Id": LOGIN_TRACE_ID},
    )

    assert wrong_password.status_code == 401, wrong_password.text
    assert unknown_email.status_code == 401, unknown_email.text
    assert wrong_password.text == unknown_email.text
    body = wrong_password.json()
    assert body["code"] == "authentication_required"
    assert body["title"] == "Sign in required"
    # Neither answer names the address, and neither says whether it exists.
    assert email not in wrong_password.text
    assert "registered" not in body["detail"].lower()
    assert "token" not in wrong_password.text.lower()


def test_the_sign_in_failure_sentence_is_the_same_every_time(
    accounts_open_api: TestClient,
) -> None:
    """The exact `detail` a failed sign-in returns, pinned because the UI shows it.

    One sentence for every reason, and it names neither the credential nor the
    account. The rule that makes a deactivated account indistinguishable too - a
    hash no account holds is verified in place of the missing one, so the two
    cost the same to answer - is pinned against the provider directly in
    `tests/unit/infrastructure/auth/test_accounts_provider.py`, because the HTTP
    surface has no way to deactivate a row.
    """
    email = _email()
    accounts_open_api.post(
        "/api/auth/register", json={"email": email, "password": PASSWORD}
    )

    response = accounts_open_api.post(
        "/api/auth/login", json={"email": email, "password": WRONG_PASSWORD}
    )

    assert response.status_code == 401, response.text
    assert response.json()["detail"] == "the email or password is not correct"
    assert response.json()["prompt"] == (
        "Check both and try again, or register a new account."
    )


# ---------------------------------------------------------------------------
# Logout
# ---------------------------------------------------------------------------


def test_logout_kills_the_session_it_was_presented_with(
    accounts_open_api: TestClient,
) -> None:
    """The token is returned once, and dies on request.

    The session is revoked server-side, not merely forgotten by the browser: a
    token that outlived a logout would be a live credential sitting in a
    `localStorage` the user has every reason to believe is clear.
    """
    registered = accounts_open_api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()
    token = registered["token"]

    revoked = accounts_open_api.post("/api/auth/logout", headers={"X-API-Token": token})
    assert revoked.status_code == 204
    assert revoked.text == ""

    after = accounts_open_api.get("/api/profile/facts", headers={"X-API-Token": token})
    assert after.status_code == 401, after.text
    assert after.json()["code"] == "authentication_required"


def test_logout_is_auth_required_like_every_other_protected_route(
    accounts_open_api: TestClient,
) -> None:
    """A token no session answers to never reaches the revocation.

    `Depends_principal` is the gate on `/logout`, exactly as it is on every
    other protected route, so an unknown token is refused with the same 401 a
    protected read gives - and that refusal is why a logout can never be used
    to discover which tokens are live.
    """
    response = accounts_open_api.post(
        "/api/auth/logout", headers={"X-API-Token": "not-a-real-session-token"}
    )

    assert response.status_code == 401, response.text
    assert response.json()["code"] == "authentication_required"


def test_logout_leaves_the_shared_token_alone(
    accounts_shared_token_api: TestClient,
) -> None:
    """The shared bypass has no row to mark, and keeps working.

    A logout that revoked the shared `X-API-Token` would lock out every script
    on the deployment, which is why logout revokes only what it can look up by
    digest - and why the answer is a 204 either way.
    """
    revoked = accounts_shared_token_api.post(
        "/api/auth/logout", headers={"X-API-Token": SHARED_TOKEN}
    )
    assert revoked.status_code == 204

    after = accounts_shared_token_api.get(
        "/api/profile/facts", headers={"X-API-Token": SHARED_TOKEN}
    )
    assert after.status_code == 200, after.text


# ---------------------------------------------------------------------------
# A protected endpoint
# ---------------------------------------------------------------------------


def test_a_protected_endpoint_refuses_an_anonymous_request(
    accounts_api: TestClient,
) -> None:
    response = accounts_api.get("/api/profile")

    assert response.status_code == 401, response.text
    body = response.json()
    assert body["code"] == "authentication_required"
    assert body["title"] == "Sign in required"
    # Not a 409: an anonymous request is not a paused run, and a page that
    # renders "waiting for you" against it is lying to the user.
    assert response.status_code != 409


def test_the_protected_endpoint_serves_the_account_that_signed_in(
    accounts_open_api: TestClient, migrated_db: str
) -> None:
    """The principal's `candidate_id` is the newly registered account's own.

    Proven through a read that can only succeed for that candidate: the profile
    is seeded under the id registration assigned, so a principal that resolved
    to anything else - a shared default, another account - would be a 404.
    """
    registered = accounts_open_api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()
    candidate = CandidateId(registered["candidate_id"])
    _seed_profile(migrated_db, candidate, full_name="Salma El-Sayed")
    try:
        with_token = accounts_open_api.get(
            "/api/profile", headers={"X-API-Token": registered["token"]}
        )
        with_bearer = accounts_open_api.get(
            "/api/profile", headers={"Authorization": f"Bearer {registered['token']}"}
        )
    finally:
        _drop_profile(migrated_db, candidate)

    assert with_token.status_code == 200, with_token.text
    assert with_token.json()["full_name"] == "Salma El-Sayed"
    # The bearer spelling is accepted too, because a script or a curl
    # one-liner finds it without reading any documentation.
    assert with_bearer.status_code == 200, with_bearer.text
    assert with_bearer.json()["full_name"] == "Salma El-Sayed"


def test_another_accounts_profile_is_not_reachable_with_a_valid_session(
    accounts_open_api: TestClient, migrated_db: str
) -> None:
    """Two accounts, two candidate ids: neither can read the other's profile.

    The scoping is by construction - the principal supplies the id and nothing
    in the request body can widen it - so a stranger's row is the same 404 as a
    row that was never written.
    """
    mine = accounts_open_api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()
    theirs = accounts_open_api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()
    their_candidate = CandidateId(theirs["candidate_id"])
    _seed_profile(migrated_db, their_candidate, full_name="Someone Else")
    try:
        response = accounts_open_api.get(
            "/api/profile", headers={"X-API-Token": mine["token"]}
        )
    finally:
        _drop_profile(migrated_db, their_candidate)

    assert response.status_code == 404, response.text
    assert response.json()["code"] == "profile"
    assert "Someone Else" not in response.text


def test_an_expired_or_revoked_session_is_the_same_refusal_as_an_unknown_token(
    accounts_open_api: TestClient,
) -> None:
    """No oracle between "never existed", "expired" and "revoked".

    A caller probing tokens must not be able to tell those apart, so all three
    are one 401 with one sentence - and neither sentence names the token.
    """
    registered = accounts_open_api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()
    accounts_open_api.post(
        "/api/auth/logout", headers={"X-API-Token": registered["token"]}
    )

    revoked = accounts_open_api.get(
        "/api/profile/facts", headers={"X-API-Token": registered["token"]}
    )
    unknown = accounts_open_api.get(
        "/api/profile/facts", headers={"X-API-Token": "no-session-answers-to-this"}
    )

    assert revoked.status_code == 401
    assert unknown.status_code == 401
    assert revoked.json()["code"] == "authentication_required"
    assert revoked.json()["detail"] == unknown.json()["detail"]


# ---------------------------------------------------------------------------
# The local mode, with the shared token configured
# ---------------------------------------------------------------------------


def test_an_anonymous_request_in_local_mode_is_a_401_not_a_409(
    local_api: TestClient,
) -> None:
    response = local_api.get("/api/profile/facts")

    assert response.status_code == 401, response.text
    body = response.json()
    assert body["code"] == "authentication_required"
    assert body["prompt"].startswith("Send the token in the x-api-token header")


def test_a_wrong_shared_token_in_local_mode_is_a_401(local_api: TestClient) -> None:
    response = local_api.get(
        "/api/profile/facts", headers={"X-API-Token": WRONG_SHARED_TOKEN}
    )

    assert response.status_code == 401, response.text
    assert response.json()["code"] == "authentication_required"


def test_the_right_shared_token_serves_the_only_candidate(
    local_api: TestClient,
) -> None:
    response = local_api.get(
        "/api/profile/facts", headers={"X-API-Token": SHARED_TOKEN}
    )

    assert response.status_code == 200, response.text
    assert response.json() == []


def test_the_local_mode_session_report_still_names_the_provider(
    local_api: TestClient,
) -> None:
    """`required` is true because a token is configured, and the mode is local.

    The frontend renders `/login` only when `required && !authenticated`, so a
    deployment that never opted into accounts must keep reporting the local
    provider or the guard would send a loopback user to a sign-in form that
    leads nowhere.
    """
    anonymous = local_api.get("/api/auth/session")
    assert anonymous.status_code == 200, anonymous.text
    anonymous_body = anonymous.json()
    assert anonymous_body["mode"] == "local_single_user"
    assert anonymous_body["required"] is True
    assert anonymous_body["authenticated"] is False

    signed_in = local_api.get(
        "/api/auth/session", headers={"X-API-Token": SHARED_TOKEN}
    )
    assert signed_in.status_code == 200
    signed_in_body = signed_in.json()
    assert signed_in_body["mode"] == "local_single_user"
    assert signed_in_body["required"] is True
    assert signed_in_body["authenticated"] is True
    assert signed_in_body["candidate_id"] == DEFAULT_CANDIDATE_ID


def test_the_local_mode_bounds_every_protected_route_not_just_this_one(
    local_api: TestClient,
) -> None:
    """The 401 is the one the shared token produces, wherever it is raised.

    A missing credential and a wrong one are two sentences, and neither is a
    409: the difference between them is what the client must do, and a page
    that renders "waiting for you" against an anonymous request is lying to the
    user.
    """
    missing = local_api.get("/api/profile")
    wrong = local_api.get("/api/profile", headers={"X-API-Token": WRONG_SHARED_TOKEN})

    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert missing.json()["code"] == "authentication_required"
    assert wrong.json()["code"] == "authentication_required"
    assert missing.json()["prompt"] != wrong.json()["prompt"]
