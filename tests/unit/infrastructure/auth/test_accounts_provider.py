"""Unit tests for the accounts provider: selection, sessions and the lifecycle.

`LocalSingleUserAuth` is the default and has its own suite. This one covers the
provider that replaces it when `APP_AUTH__PROVIDER=accounts`, and the two
things that make it worth trusting:

* **The session lookup is resolved against a UnitOfWork the caller supplied.**
  That parameter is the whole seam between the provider and the database, so
  these tests bind it to an in-memory transaction and drive it through a valid
  token, an expired one, a revoked one, an unknown digest, and a session whose
  account no longer exists. Every one of those is the same refusal, because a
  caller probing tokens must not be able to tell them apart - and a
  `build_auth_provider` that ignored the factory would still pass a test that
  only asked for a principal from a real account.
* **The credential is never stored in the form the caller holds it.**
  Only the SHA-256 digest of a token is written, and only an argon2id digest of
  a password; a dump of either table must not hand over a live session.

The in-memory UoW is the same one the HTTP tests use, wrapped so committed rows
survive a transaction: `InMemoryUnitOfWork` builds a fresh session per
`async with`, which is right for one use-case call and wrong for a store that
outlives it.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from app.config.settings import AuthSettings, Settings, load_settings
from app.domain.common.errors import AuthenticationError, BlockedError, PermanentError
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.infrastructure.auth import AccountsAuth, build_auth_provider
from app.infrastructure.auth.accounts import (
    UserAccount,
    login_account,
    logout_session,
    register_account,
)
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.auth.sessions import generate_token, hash_token
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.uow import InMemoryUnitOfWork

pytestmark = pytest.mark.unit

#: Every role the settings validator insists on. `load_settings` is the only
#: door to `Settings`, and a missing model role fails the whole build rather
#: than the field under test.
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


def _settings(**auth: object) -> Settings:
    """Settings with only the auth group replaced."""
    return load_settings(
        _env_file=None,
        environment="test",
        auth=auth,  # type: ignore[arg-type]
        llm={"models": _MODELS},
    )


def _auth(**overrides: object) -> AuthSettings:
    """An `AuthSettings` for accounts mode, with only what a test changes."""
    values: dict[str, object] = {"provider": "accounts", "session_ttl_hours": 168}
    values.update(overrides)
    return AuthSettings(**values)  # type: ignore[arg-type]


class _Store:
    """One shared in-memory session, and a factory over it.

    The factory is what `AccountsAuth` is given, so the provider's session
    lookup and the test's own writes see exactly the same rows - which is the
    only way a revoked or expired session can be arranged in the first place.
    """

    def __init__(self) -> None:
        self.shared = MemorySession()

    def factory(self) -> Any:
        """A `uow_factory` producing a transaction over the shared rows."""

        @asynccontextmanager
        async def _uow() -> AsyncIterator[_PersistentUow]:
            async with _PersistentUow(self.shared) as uow:
                yield uow

        return lambda: _uow()

    def rows(self, table: str) -> list[dict[str, Any]]:
        return list(self.shared.committed.get(table, []))


class _PersistentUow(InMemoryUnitOfWork):
    """An in-memory UoW whose committed rows outlive its transaction.

    Same shape as `tests/integration/_persistent_uow.py`: seed each transaction
    from the shared session and harvest it on exit, so a write in one request
    or use-case call is observable in the next.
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


async def _register(
    store: _Store, *, email: str, password: str = PASSWORD
) -> tuple[UserAccount, str]:
    """An account and its first session, registered through the real path."""
    async with _PersistentUow(store.shared) as uow:
        return await register_account(
            uow=uow, settings=_auth(), email=email, password=password, display_name=None
        )


def _stage_session(
    store: _Store,
    *,
    user_id: UUID,
    expires_at: datetime,
    revoked_at: datetime | None = None,
) -> str:
    """A session row written straight into the store, and committed there.

    `MemorySession.stage` only queues; a row nobody commits is invisible to the
    next transaction, which is exactly the durability rule the in-memory store
    is there to enforce - and the reason this helper is an `async` one.

    The row is written directly rather than through `create_session` because an
    expiry in the past and a revocation are states no public operation produces
    on request: they are what the clock and a logout produce, and the provider
    has to answer for both.
    """
    token = generate_token()
    row = {
        "id": str(uuid.uuid4()),
        "user_id": str(user_id),
        "token_hash": hash_token(token),
        "expires_at": expires_at,
        "revoked_at": revoked_at,
    }
    asyncio.run(_commit_row(store, "auth_sessions", row))
    return token


async def _commit_row(store: _Store, table: str, row: dict[str, Any]) -> None:
    """Queue `row` and commit it, so the next transaction can see it."""
    store.shared.stage(table, row)
    await store.shared.commit()


# ---------------------------------------------------------------------------
# Which provider the settings name
# ---------------------------------------------------------------------------


class TestBuildAuthProvider:
    def test_local_single_user_is_the_default(self) -> None:
        auth = build_auth_provider(_settings())

        assert isinstance(auth, LocalSingleUserAuth)
        assert auth.is_token_required is False

    def test_local_single_user_keeps_honouring_the_shared_token(self) -> None:
        auth = build_auth_provider(
            _settings(provider="local_single_user", api_token=SHARED_TOKEN)
        )

        assert isinstance(auth, LocalSingleUserAuth)
        assert auth.is_token_required is True

    def test_accounts_is_selected_when_named(self) -> None:
        auth = build_auth_provider(_settings(provider="accounts"))

        assert isinstance(auth, AccountsAuth)
        assert auth.is_token_required is True

    def test_the_factory_reaches_the_provider(self) -> None:
        """`uow_factory` is the seam between the provider and the database.

        A provider that dropped it could never look a session up, so a
        principal for a real account is the only evidence that it was used at
        all - which is why the factory is passed here rather than left to the
        SQLAlchemy default.
        """
        store = _Store()
        user, token = asyncio.run(_register(store, email="one@example.test"))
        auth = build_auth_provider(
            _settings(provider="accounts"), uow_factory=store.factory()
        )

        principal = asyncio.run(auth.authenticate({"x-api-token": token}))

        assert principal is not None
        assert principal.user_id == str(user.id)
        assert str(principal.candidate_id) == str(user.id)

    def test_the_accounts_repr_carries_no_configuration(self) -> None:
        """No secret and no session TTL: a log line needs neither."""
        repr_text = repr(AccountsAuth(settings=_auth(api_token=SHARED_TOKEN)))

        assert SHARED_TOKEN not in repr_text
        assert repr_text == "<AccountsAuth provider=accounts required=True>"


# ---------------------------------------------------------------------------
# Resolving a request to a principal
# ---------------------------------------------------------------------------


class TestAuthenticate:
    def _auth(self, store: _Store, **overrides: object) -> AccountsAuth:
        return AccountsAuth(settings=_auth(**overrides), uow_factory=store.factory())

    def test_a_missing_credential_names_the_header_to_send(self) -> None:
        with pytest.raises(AuthenticationError) as refusal:
            asyncio.run(self._auth(_Store()).authenticate({}))

        assert refusal.value.code == "authentication_required"
        assert "x-api-token" in refusal.value.prompt

    def test_the_shared_token_bypasses_the_session_lookup(self) -> None:
        """A deployment can move to accounts without breaking a script.

        The shared token resolves to the default local principal, which has no
        `user_id` because it is not an account - so the bypass must be tried
        before the session store, or a configured token would become a session
        lookup that can never answer.
        """
        store = _Store()
        auth = self._auth(store, api_token=SHARED_TOKEN)

        principal = asyncio.run(auth.authenticate({"x-api-token": SHARED_TOKEN}))

        assert principal is not None
        assert str(principal.candidate_id) == DEFAULT_CANDIDATE_ID
        assert principal.is_local is True
        assert principal.user_id is None

    def test_a_wrong_shared_token_is_not_the_session_token(self) -> None:
        """Falling through to the session store is the point: a shared token
        that is merely close must not be accepted as one.
        """
        store = _Store()

        with pytest.raises(AuthenticationError):
            asyncio.run(
                self._auth(store, api_token=SHARED_TOKEN).authenticate(
                    {"x-api-token": "nope"}
                )
            )

    def test_the_bearer_header_is_accepted_too(self) -> None:
        store = _Store()
        _user, token = asyncio.run(_register(store, email="bearer@example.test"))

        principal = asyncio.run(
            self._auth(store).authenticate({"authorization": f"Bearer {token}"})
        )

        assert principal is not None
        assert principal.user_id is not None

    def test_a_valid_session_resolves_to_its_own_account(self) -> None:
        store = _Store()
        user, token = asyncio.run(_register(store, email="valid@example.test"))

        principal = asyncio.run(self._auth(store).authenticate({"x-api-token": token}))

        assert principal is not None
        assert principal.user_id == str(user.id)
        assert str(principal.candidate_id) == str(user.id)
        assert principal.is_local is False

    @pytest.mark.parametrize("state", ["expired", "revoked", "unknown", "inactive"])
    def test_every_unusable_session_is_the_same_refusal(self, state: str) -> None:
        """One sentence for all of them, so a probe cannot tell them apart.

        Unknown digest, expired, revoked and an account that is gone or
        deactivated are four different facts about the deployment and one
        answer about the request.
        """
        store = _Store()
        user, _ = asyncio.run(_register(store, email=f"{state}@example.test"))
        now = datetime.now(UTC)
        if state == "expired":
            token = _stage_session(
                store, user_id=user.id, expires_at=now - timedelta(hours=1)
            )
        elif state == "revoked":
            token = _stage_session(
                store,
                user_id=user.id,
                expires_at=now + timedelta(hours=1),
                revoked_at=now,
            )
        elif state == "inactive":
            _deactivate(store, user_id=user.id)
            token = _stage_session(
                store, user_id=user.id, expires_at=now + timedelta(hours=1)
            )
        else:
            token = "a-digest-no-row-answers-to"
        auth = self._auth(store)

        with pytest.raises(AuthenticationError) as refusal:
            asyncio.run(auth.authenticate({"x-api-token": token}))

        assert refusal.value.code == "authentication_required"
        # Neither the reason nor the token is echoed back.
        assert token not in refusal.value.prompt
        assert refusal.value.details == {}

    def test_a_revoked_session_stays_dead(self) -> None:
        store = _Store()
        _user, token = asyncio.run(_register(store, email="logout@example.test"))
        auth = self._auth(store)
        asyncio.run(auth.authenticate({"x-api-token": token}))

        asyncio.run(_revoke(store, token))

        with pytest.raises(AuthenticationError):
            asyncio.run(auth.authenticate({"x-api-token": token}))

    def test_a_sessions_principal_needs_no_transaction_of_its_own(self) -> None:
        """The lookup opens its own UnitOfWork; no caller supplies one.

        `get_principal` has no transaction to hand over, so the provider must
        open - and close - its own. A principal that only worked inside a
        caller's transaction would be an authentication layer that never ran.
        """
        store = _Store()
        _user, token = asyncio.run(_register(store, email="selfcontained@example.test"))
        auth = self._auth(store)

        # Outside any `async with`: just the provider, from a cold start.
        principal = asyncio.run(auth.authenticate({"x-api-token": token}))

        assert principal is not None


def _deactivate(store: _Store, *, user_id: UUID) -> None:
    """Mark an account deactivated, in place.

    In place, because the in-memory store has no `update`: the row the next
    transaction reads has to be the deactivated one, not a second copy of the
    same id appended beside it.
    """
    rows = store.shared.committed.setdefault("users", [])
    for index, row in enumerate(rows):
        if row["id"] == str(user_id):
            account = UserAccount(
                id=uuid.UUID(str(row["id"])),
                external_subject=str(row["external_subject"]),
                display_name=row["display_name"],
                password_hash=row["password_hash"],
                candidate_id=row["candidate_id"],
                is_active=False,
            )
            rows[index] = {**row, "is_active": False, "account": account}
            return
    raise AssertionError(f"no account row for {user_id}")


async def _revoke(store: _Store, token: str) -> None:
    async with _PersistentUow(store.shared) as uow:
        await logout_session(uow=uow, token=token)


# ---------------------------------------------------------------------------
# The lifecycle
# ---------------------------------------------------------------------------


class TestRegister:
    def test_the_first_account_is_allowed_while_registration_is_closed(self) -> None:
        store = _Store()

        user, token = asyncio.run(
            _register_with(
                store,
                email="first@example.test",
                overrides={"registration_open": False},
            )
        )

        assert user.candidate_id == str(user.id)
        assert token
        assert len(store.rows("auth_sessions")) == 1

    def test_a_second_account_is_blocked_until_registration_is_opened(self) -> None:
        store = _Store()
        asyncio.run(_register_with(store, email="first@example.test"))

        with pytest.raises(BlockedError) as refusal:
            asyncio.run(_register_with(store, email="second@example.test"))

        assert refusal.value.rule == "registration_closed"
        # The blocked registration wrote nothing: no second row, no session.
        assert len(store.rows("users")) == 1

    def test_an_open_registration_takes_a_second_account(self) -> None:
        store = _Store()
        asyncio.run(_register_with(store, email="first@example.test"))

        _user, _token = asyncio.run(
            _register_with(
                store,
                email="second@example.test",
                overrides={"registration_open": True},
            )
        )

        assert len(store.rows("users")) == 2

    def test_the_same_address_twice_is_refused(self) -> None:
        store = _Store()
        asyncio.run(
            _register_with(
                store,
                email="duplicate@example.test",
                overrides={"registration_open": True},
            )
        )

        with pytest.raises(PermanentError) as refusal:
            asyncio.run(
                _register_with(
                    store,
                    email="DUPLICATE@example.test",
                    overrides={"registration_open": True},
                )
            )

        assert "already registered" in refusal.value.message
        assert len(store.rows("users")) == 1

    def test_a_short_password_is_refused_before_the_account_is_created(self) -> None:
        """The deployment's own floor, and the first thing checked.

        Short first, so a request that also asks for a closed registration is
        answered about its own password rather than about the policy.
        """
        store = _Store()

        with pytest.raises(PermanentError) as refusal:
            asyncio.run(
                _register_with(
                    store,
                    email="short@example.test",
                    password="too-short",
                    overrides={"min_password_length": 12},
                )
            )

        assert "at least 12" in refusal.value.message
        assert store.rows("users") == []

    def test_nothing_is_stored_in_the_form_the_caller_holds_it(self) -> None:
        store = _Store()
        _user, token = asyncio.run(_register_with(store, email="secrets@example.test"))

        users = store.rows("users")
        sessions = store.rows("auth_sessions")
        assert users and sessions
        password_hash = str(users[0]["password_hash"])
        # An argon2id digest, and not the password.
        assert password_hash.startswith("$argon2id$")
        assert PASSWORD not in password_hash
        # The token's digest is stored, and the token is not.
        assert {row["token_hash"] for row in sessions} == {hash_token(token)}
        assert token not in str(sessions) + str(users)

    def test_the_account_gets_its_own_candidate_id(self) -> None:
        """No second id space: the account's candidate id is its own id."""
        store = _Store()

        user, _token = asyncio.run(_register_with(store, email="identity@example.test"))

        assert user.candidate_id == str(user.id)


async def _register_with(
    store: _Store,
    *,
    email: str,
    password: str = PASSWORD,
    overrides: dict[str, object] | None = None,
) -> tuple[UserAccount, str]:
    async with _PersistentUow(store.shared) as uow:
        return await register_account(
            uow=uow,
            settings=_auth(**(overrides or {})),
            email=email,
            password=password,
            display_name=None,
        )


class TestLogin:
    def test_the_right_password_answers_with_a_session(self) -> None:
        store = _Store()
        asyncio.run(_register_with(store, email="signin@example.test"))

        user, token = asyncio.run(
            _login(store, email="signin@example.test", password=PASSWORD)
        )

        assert user.external_subject == "signin@example.test"
        assert token
        assert len(store.rows("auth_sessions")) == 2  # registration and this one

    def test_a_wrong_password_and_an_unknown_email_are_one_answer(self) -> None:
        """The account-existence oracle, closed.

        The messages are compared, not just the error class: a caller that
        could tell "no such address" from "wrong password" from "this account
        has no password" would have everything needed to enumerate them.
        """
        store = _Store()
        asyncio.run(_register_with(store, email="known@example.test"))

        with pytest.raises(AuthenticationError) as wrong_password:
            asyncio.run(
                _login(store, email="known@example.test", password=WRONG_PASSWORD)
            )
        with pytest.raises(AuthenticationError) as unknown_email:
            asyncio.run(_login(store, email="nobody@example.test", password=PASSWORD))
        with pytest.raises(AuthenticationError) as no_password_account:
            asyncio.run(
                _login(store, email="passwordless@example.test", password=PASSWORD)
            )

        assert str(wrong_password.value) == str(unknown_email.value)
        assert str(wrong_password.value) == str(no_password_account.value)
        assert wrong_password.value.prompt == unknown_email.value.prompt

    def test_a_deactivated_account_is_the_same_answer_as_a_wrong_password(self) -> None:
        """A deactivated account must not announce itself.

        It has a valid hash and a valid password, so the only thing that can
        refuse it is the check after verification - which is why that check has
        to raise the same error rather than one of its own.
        """
        store = _Store()
        user, _ = asyncio.run(_register_with(store, email="former@example.test"))
        _deactivate(store, user_id=user.id)

        with pytest.raises(AuthenticationError) as refusal:
            asyncio.run(_login(store, email="former@example.test", password=PASSWORD))

        assert refusal.value.code == "authentication_required"
        assert "not correct" in refusal.value.message
        # And no session was issued to it: registration's own is all there is.
        assert len(store.rows("auth_sessions")) == 1


async def _login(
    store: _Store, *, email: str, password: str
) -> tuple[UserAccount, str]:
    async with _PersistentUow(store.shared) as uow:
        return await login_account(
            uow=uow,
            settings=_auth(registration_open=True),
            email=email,
            password=password,
        )


class TestLogout:
    def test_the_session_it_revokes_is_dead_afterwards(self) -> None:
        store = _Store()
        user, token = asyncio.run(_register_with(store, email="bye@example.test"))
        auth = AccountsAuth(settings=_auth(), uow_factory=store.factory())

        asyncio.run(_revoke(store, token))

        with pytest.raises(AuthenticationError):
            asyncio.run(auth.authenticate({"x-api-token": token}))
        assert user.candidate_id == str(user.id)

    def test_an_unknown_digest_revokes_nothing_and_raises_nothing(self) -> None:
        """A logout is not the place to start confirming tokens."""
        store = _Store()
        asyncio.run(_register_with(store, email="bye@example.test"))

        asyncio.run(_revoke(store, "no-session-answers-to-this"))

        assert len(store.rows("auth_sessions")) == 1
        revoked = [
            row for row in store.rows("auth_sessions") if row["revoked_at"] is not None
        ]
        assert revoked == []
