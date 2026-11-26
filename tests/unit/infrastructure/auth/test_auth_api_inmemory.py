"""The auth HTTP contract on the in-memory store: the same surface, no database.

`tests/integration/test_auth_api.py` runs these routes against the real
factory and a real Postgres, which is where the contract is finally held to.
This file is the same contract without either: a FastAPI app carrying the auth
and profile routers, the shipped problem+json handlers, and an in-memory
UnitOfWork the provider is bound to through `build_auth_provider`'s
`uow_factory`.

That is worth a suite of its own for three reasons. It runs everywhere the unit
suite runs, so the contract does not silently depend on a container being up.
It runs fast, so the authentication surface can be asserted on every commit
rather than nightly. And - the reason it exists at all - the in-memory store is
where a session's *state* can be arranged: an expiry in the past, a revoked
row, an account that has been deactivated. The HTTP surface has no way to
produce those, so the only way to prove that a protected route answers them
all with the same 401 is to write the row and then make the request.

The shape asserted here is deliberately the same as the integration file's, so
a change that satisfies one and breaks the other is visible immediately.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config.settings import Settings, load_settings
from app.domain.candidate.career import CandidateProfile
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, CandidateId, ResumeId
from app.infrastructure.auth import build_auth_provider
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.interfaces.api.app import API_PREFIX
from app.interfaces.api.middleware.errors import register_exception_handlers
from app.interfaces.api.routers import auth as auth_router
from app.interfaces.api.routers import profile as profile_router

pytestmark = pytest.mark.unit

#: Every role the settings validator insists on, so a missing one cannot fail
#: the whole build instead of the assertion under test.
_MODELS: dict[str, str] = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

#: Stand-ins for a deployment's configuration, named for their role rather than
#: their content, and never a real credential.
PASSWORD = "a-long-enough-password"
WRONG_PASSWORD = "not-the-right-password"
SHARED_TOKEN = "s3cret"
WRONG_SHARED_TOKEN = "not-the-configured-token"

RESUME_ID = ResumeId("0f2b1c3d-4e5f-4a6b-8c9d-0e1f2a3b4c5d")


class _PersistentUow(InMemoryUnitOfWork):
    """An in-memory UoW whose committed rows survive across requests.

    The shared double from `tests/integration/_persistent_uow.py`, written for
    the same reason: `InMemoryUnitOfWork` builds a fresh session per
    transaction, which loses a registration between the request that made it
    and the request that has to authenticate against it.
    """

    def __init__(self, shared: MemorySession) -> None:
        super().__init__()
        self._shared = shared

    async def __aenter__(self) -> _PersistentUow:
        await super().__aenter__()
        for table, rows in self._shared.committed.items():
            self.session.committed.setdefault(table, []).extend(rows)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: Any,
    ) -> None:
        session = self._session
        await super().__aexit__(exc_type, exc, tb)
        if session is not None:
            self._shared.committed = {
                table: list(rows) for table, rows in session.committed.items()
            }


def _settings(**auth: object) -> Settings:
    """Settings with only the auth group replaced."""
    return load_settings(
        _env_file=None,
        environment="test",
        auth=auth,  # type: ignore[arg-type]
        llm={"models": _MODELS},
    )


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


class _AuthApi:
    """The auth surface over one shared in-memory transaction."""

    def __init__(self, **auth: object) -> None:
        self.settings = _settings(**auth)
        self.shared = MemorySession()

        def factory() -> Any:
            return _PersistentUow(self.shared)

        app = FastAPI()
        app.state.settings = self.settings
        app.state.auth = build_auth_provider(self.settings, uow_factory=factory)
        app.include_router(auth_router.router, prefix=API_PREFIX)
        app.include_router(profile_router.router, prefix=API_PREFIX)
        register_exception_handlers(app)

        # The auth router's `uow` dependency enters the unit of work itself, so
        # its override has to do the same; the profile router's returns one its
        # handler enters.
        async def _entered_uow() -> AsyncIterator[InMemoryUnitOfWork]:
            async with _PersistentUow(self.shared) as uow:
                yield uow

        app.dependency_overrides[auth_router.get_uow] = _entered_uow
        app.dependency_overrides[profile_router.get_uow] = lambda: _PersistentUow(
            self.shared
        )
        self.client = TestClient(app)

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.client.get(path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self.client.post(path, **kwargs)

    def rows(self, table: str) -> list[dict[str, Any]]:
        return list(self.shared.committed.get(table, []))

    def seed_profile(self, candidate: CandidateId, *, full_name: str) -> None:
        """A profile row for `candidate`, written before any request."""

        async def _run() -> None:
            async with _PersistentUow(self.shared) as uow:
                await uow.repositories.candidate_profiles.upsert(
                    _profile(candidate, full_name=full_name)
                )
                await uow.commit()

        asyncio.run(_run())

    def revoke_every_session(self, *, at: datetime | None = None) -> None:
        """Mark every session revoked, as a server-side sweep would."""

        async def _run() -> None:
            moment = at or datetime.now(UTC)
            sessions = self.shared.committed.setdefault("auth_sessions", [])
            for row in sessions:
                row["revoked_at"] = moment

        asyncio.run(_run())


def _email() -> str:
    """An address no other test has used, so dedup cannot be crossed."""
    return f"founder-{uuid.uuid4().hex[:12]}@example.test"


def _accounts_api(**auth: object) -> _AuthApi:
    return _AuthApi(provider="accounts", **auth)


# ---------------------------------------------------------------------------
# Reading the session
# ---------------------------------------------------------------------------


def test_an_anonymous_caller_learns_that_this_deployment_needs_a_credential() -> None:
    response = _accounts_api().get("/api/auth/session")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "mode": "accounts",
        "required": True,
        "authenticated": False,
        "candidate_id": None,
        "display_name": None,
        "token": None,
    }


def test_the_session_route_is_the_one_endpoint_a_refused_credential_does_not_close() -> (
    None
):
    """A 401 here would hide the difference between "sign in" and "broken".

    The caller asking this question is the one caller with no credential, so a
    refused token is reported as `authenticated: false` rather than raised.
    """
    api = _accounts_api()

    response = api.get("/api/auth/session", headers={"X-API-Token": WRONG_SHARED_TOKEN})

    assert response.status_code == 200, response.text
    assert response.json()["authenticated"] is False


def test_the_shared_token_bypass_still_yields_the_local_candidate() -> None:
    api = _accounts_api(api_token=SHARED_TOKEN)

    response = api.get("/api/auth/session", headers={"X-API-Token": SHARED_TOKEN})

    assert response.status_code == 200, response.text
    assert response.json()["candidate_id"] == DEFAULT_CANDIDATE_ID
    assert response.json()["authenticated"] is True


def test_the_bearer_header_is_accepted_as_well_as_the_api_token() -> None:
    api = _accounts_api()
    token = api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()["token"]

    response = api.get(
        "/api/profile/facts", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200, response.text


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_the_first_account_is_allowed_on_a_closed_deployment_and_gets_a_token() -> None:
    api = _accounts_api()

    response = api.post(
        "/api/auth/register",
        json={"email": _email(), "password": PASSWORD, "display_name": "  Salma  "},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["mode"] == "accounts"
    assert body["required"] is True
    assert body["authenticated"] is True
    assert body["display_name"] == "Salma"
    assert body["candidate_id"]
    assert body["token"]


def test_the_token_answers_for_the_account_it_was_issued_to() -> None:
    api = _accounts_api()
    registered = api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()

    response = api.get(
        "/api/auth/session", headers={"X-API-Token": registered["token"]}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["authenticated"] is True
    assert body["candidate_id"] == registered["candidate_id"]
    # The name is only in the sign-in response: a `Principal` does not carry
    # one, so a reload learns the candidate id but not the name.
    assert body["display_name"] is None
    assert body["token"] is None


def test_a_second_account_is_refused_when_registration_is_closed() -> None:
    api = _accounts_api()
    api.post("/api/auth/register", json={"email": _email(), "password": PASSWORD})

    response = api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    )

    assert response.status_code == 403, response.text
    body = response.json()
    assert body["code"] == "blocked"
    assert body["rule"] == "registration_closed"


def test_an_address_already_registered_is_refused_while_registration_is_open() -> None:
    api = _accounts_api(registration_open=True)
    email = _email()
    api.post("/api/auth/register", json={"email": email, "password": PASSWORD})

    response = api.post(
        "/api/auth/register", json={"email": email.upper(), "password": PASSWORD}
    )

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "permanent"


def test_a_password_below_the_deployments_floor_is_refused_before_anything_is_written() -> (
    None
):
    api = _accounts_api(registration_open=True, min_password_length=16)

    response = api.post(
        "/api/auth/register", json={"email": _email(), "password": "too-short"}
    )

    assert response.status_code == 422, response.text
    assert "at least 16 characters" in response.json()["detail"]
    assert api.rows("users") == []


def test_a_body_that_is_not_an_address_is_a_field_error() -> None:
    response = _accounts_api().post(
        "/api/auth/register", json={"email": "not-an-address", "password": PASSWORD}
    )

    assert response.status_code == 422
    assert response.json()["code"] == "request_invalid"


def test_nothing_is_stored_in_the_form_the_caller_holds_it() -> None:
    """Only an argon2id digest of the password, and only a digest of the token.

    A dump of the accounts tables has to hand over neither a password nor a
    live session, so the token itself must not appear anywhere in either row.
    """
    api = _accounts_api()
    body = api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()

    users = api.rows("users")
    sessions = api.rows("auth_sessions")
    assert users and sessions
    password_hash = str(users[0]["password_hash"])
    assert password_hash.startswith("$argon2id$")
    assert PASSWORD not in password_hash
    assert body["token"] not in str(sessions) + str(users)


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------


def test_login_answers_with_a_session_for_the_account_it_names() -> None:
    api = _accounts_api()
    email = _email()
    api.post(
        "/api/auth/register",
        json={"email": email, "password": PASSWORD, "display_name": "Salma"},
    )

    response = api.post("/api/auth/login", json={"email": email, "password": PASSWORD})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "accounts"
    assert body["authenticated"] is True
    assert body["display_name"] == "Salma"
    assert body["token"]
    assert body["candidate_id"]


def test_a_wrong_password_and_an_unknown_email_are_the_same_answer() -> None:
    """The account-existence oracle, closed.

    Whole bodies, compared as strings: any field that differs - a different
    detail, a different title, a rule naming the reason - is the oracle. There
    is no trace-id middleware on this app, so the comparison holds with nothing
    held still.
    """
    api = _accounts_api()
    email = _email()
    api.post("/api/auth/register", json={"email": email, "password": PASSWORD})

    wrong_password = api.post(
        "/api/auth/login", json={"email": email, "password": WRONG_PASSWORD}
    )
    unknown_email = api.post(
        "/api/auth/login", json={"email": _email(), "password": PASSWORD}
    )

    assert wrong_password.status_code == 401, wrong_password.text
    assert unknown_email.status_code == 401, unknown_email.text
    assert wrong_password.text == unknown_email.text
    assert wrong_password.json()["code"] == "authentication_required"
    assert email not in wrong_password.text


# ---------------------------------------------------------------------------
# Logout
# ---------------------------------------------------------------------------


def test_logout_kills_the_session_it_was_presented_with() -> None:
    api = _accounts_api()
    token = api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()["token"]

    revoked = api.post("/api/auth/logout", headers={"X-API-Token": token})

    assert revoked.status_code == 204
    assert revoked.text == ""
    after = api.get("/api/profile/facts", headers={"X-API-Token": token})
    assert after.status_code == 401, after.text
    assert after.json()["code"] == "authentication_required"


def test_logout_is_auth_required_like_every_other_protected_route() -> None:
    """A token no session answers to never reaches the revocation.

    That refusal is also what stops `/logout` from being used to discover which
    tokens are live: a 204 would confirm one, a 401 asks for a credential.
    """
    api = _accounts_api()

    response = api.post(
        "/api/auth/logout", headers={"X-API-Token": "not-a-real-session-token"}
    )

    assert response.status_code == 401, response.text
    assert response.json()["code"] == "authentication_required"


def test_logout_leaves_the_shared_token_alone() -> None:
    """The bypass resolves to a principal with no session row to mark."""
    api = _accounts_api(api_token=SHARED_TOKEN)

    assert (
        api.post("/api/auth/logout", headers={"X-API-Token": SHARED_TOKEN}).status_code
        == 204
    )
    after = api.get("/api/profile/facts", headers={"X-API-Token": SHARED_TOKEN})

    assert after.status_code == 200, after.text


# ---------------------------------------------------------------------------
# A protected endpoint
# ---------------------------------------------------------------------------


def test_a_protected_endpoint_refuses_an_anonymous_request() -> None:
    response = _accounts_api().get("/api/profile")

    assert response.status_code == 401, response.text
    body = response.json()
    assert body["code"] == "authentication_required"
    assert body["title"] == "Sign in required"
    # Not a 409: an anonymous request is not a paused run.
    assert response.status_code != 409


def test_the_protected_endpoint_serves_the_account_that_signed_in() -> None:
    """The principal's `candidate_id` is the newly registered account's own.

    Proven with a read that can only succeed for that candidate: the profile is
    seeded under the id registration assigned, so a principal that resolved to
    anything else would be the 404 this test would otherwise get.
    """
    api = _accounts_api()
    registered = api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()
    candidate = CandidateId(registered["candidate_id"])
    api.seed_profile(candidate, full_name="Salma El-Sayed")

    with_token = api.get("/api/profile", headers={"X-API-Token": registered["token"]})
    with_bearer = api.get(
        "/api/profile", headers={"Authorization": f"Bearer {registered['token']}"}
    )

    assert with_token.status_code == 200, with_token.text
    assert with_token.json()["full_name"] == "Salma El-Sayed"
    assert with_bearer.status_code == 200, with_bearer.text
    assert with_bearer.json()["full_name"] == "Salma El-Sayed"


def test_another_accounts_profile_is_not_reachable_with_a_valid_session() -> None:
    api = _accounts_api(registration_open=True)
    mine = api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()
    theirs = api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()
    api.seed_profile(CandidateId(theirs["candidate_id"]), full_name="Someone Else")

    response = api.get("/api/profile", headers={"X-API-Token": mine["token"]})

    assert response.status_code == 404, response.text
    assert response.json()["code"] == "profile"
    assert "Someone Else" not in response.text


def test_a_revoked_session_is_the_same_refusal_as_an_unknown_token() -> None:
    """No oracle between "never existed" and "was revoked".

    This is the state the HTTP surface cannot produce on its own, which is why
    this file exists: the row is revoked directly, then the request is made.
    """
    api = _accounts_api()
    token = api.post(
        "/api/auth/register", json={"email": _email(), "password": PASSWORD}
    ).json()["token"]
    api.revoke_every_session()

    revoked = api.get("/api/profile/facts", headers={"X-API-Token": token})
    unknown = api.get(
        "/api/profile/facts", headers={"X-API-Token": "no-session-answers-to-this"}
    )

    assert revoked.status_code == 401
    assert unknown.status_code == 401
    assert revoked.json()["code"] == "authentication_required"
    assert revoked.json()["detail"] == unknown.json()["detail"]


# ---------------------------------------------------------------------------
# The local mode, with the shared token configured
# ---------------------------------------------------------------------------


def _local_api() -> _AuthApi:
    return _AuthApi(provider="local_single_user", api_token=SHARED_TOKEN)


def test_an_anonymous_request_in_local_mode_is_a_401_not_a_409() -> None:
    response = _local_api().get("/api/profile/facts")

    assert response.status_code == 401, response.text
    body = response.json()
    assert body["code"] == "authentication_required"
    assert body["prompt"].startswith("Send the token in the x-api-token header")


def test_a_wrong_shared_token_in_local_mode_is_a_401() -> None:
    response = _local_api().get(
        "/api/profile/facts", headers={"X-API-Token": WRONG_SHARED_TOKEN}
    )

    assert response.status_code == 401, response.text
    assert response.json()["code"] == "authentication_required"


def test_the_right_shared_token_serves_the_only_candidate() -> None:
    response = _local_api().get(
        "/api/profile/facts", headers={"X-API-Token": SHARED_TOKEN}
    )

    assert response.status_code == 200, response.text
    assert response.json() == []


def test_the_local_mode_session_report_still_names_the_provider() -> None:
    api = _local_api()

    anonymous = api.get("/api/auth/session")
    assert anonymous.status_code == 200, anonymous.text
    anonymous_body = anonymous.json()
    assert anonymous_body["mode"] == "local_single_user"
    assert anonymous_body["required"] is True
    assert anonymous_body["authenticated"] is False

    signed_in = api.get("/api/auth/session", headers={"X-API-Token": SHARED_TOKEN})
    assert signed_in.status_code == 200
    signed_in_body = signed_in.json()
    assert signed_in_body["mode"] == "local_single_user"
    assert signed_in_body["required"] is True
    assert signed_in_body["authenticated"] is True
    assert signed_in_body["candidate_id"] == DEFAULT_CANDIDATE_ID


def test_a_local_deployment_with_no_token_stays_open_and_reports_it() -> None:
    """The default configuration, unchanged: nothing to sign in as.

    `required: false` is what keeps the frontend's root guard off `/login`, so
    a loopback install with no token must keep answering this way.
    """
    api = _AuthApi(provider="local_single_user")

    response = api.get("/api/auth/session")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "mode": "local_single_user",
        "required": False,
        "authenticated": True,
        "candidate_id": DEFAULT_CANDIDATE_ID,
        "display_name": None,
        "token": None,
    }
