"""Per-user accounts: the provider, and the operations that mint a session.

Two things live here, and they belong together because they share one
transaction shape and one secret-handling rule.

`AccountsAuth` is the `AuthProvider` implementation selected by
`APP_AUTH__PROVIDER=accounts`. It resolves a request to a `Principal` from a
session token, and it keeps the shared `X-API-Token` bypass working: a
deployment that sets `APP_AUTH__API_TOKEN` can move to accounts without
breaking a script that already sends the token.

`register_account`, `login_account` and `logout_session` are what
`routers/auth.py` serves. They live here rather than in `app/application`
because there is no port to inject a user store through - the accounts
provider *is* the store's only consumer - and because the session lookup in
`authenticate` needs a UnitOfWork of its own, which no caller of
`get_principal` is in a position to hand over.

The secret-handling rule is the same in both: no token, no password and no
hash is ever logged, returned beyond the single sign-in response that issues
one, or rendered by a `repr`.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final
from uuid import UUID

from app.config.settings import AuthSettings
from app.domain.common.errors import AuthenticationError, BlockedError, PermanentError
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, CandidateId
from app.domain.ports import AuthProvider, Principal
from app.infrastructure.auth.local_single_user import TOKEN_HEADER
from app.infrastructure.auth.password import (
    hash_password,
    invalid_credentials_error,
    verify_password,
)
from app.infrastructure.auth.sessions import generate_token, hash_token
from app.infrastructure.observability.metrics import AUTH_LOGIN_FAILURES

if TYPE_CHECKING:
    from app.domain.ports import UnitOfWork

#: The conventional spelling of the bearer header. `X-API-Token` is primary -
#: the frontend sends it on every request, including the SSE stream - and this
#: one is accepted because a script or a curl one-liner finds it without
#: reading any documentation.
AUTHORIZATION_HEADER: Final[str] = "authorization"


@dataclass(frozen=True, slots=True)
class UserAccount:
    """A `users` row as the accounts provider needs it.

    A dataclass rather than the ORM model so the in-memory repository can
    present the same shape and no caller has to know which store answered.
    """

    id: UUID
    #: The email, normalised. Doubles as the external subject, which is why a
    #: second registration with the same address is refused.
    external_subject: str
    display_name: str | None = None
    password_hash: str | None = None
    candidate_id: str | None = None
    is_active: bool = True


@dataclass(frozen=True, slots=True)
class AuthSession:
    """An `auth_sessions` row: a digest, an expiry, and a revocation."""

    id: UUID
    user_id: UUID
    token_hash: str
    expires_at: datetime
    revoked_at: datetime | None = None


def normalise_email(email: str) -> str:
    """The form an email is stored and looked up in.

    Every provider treats the whole address case-insensitively in practice,
    so a lookup that depended on how the address was typed would be a
    duplicate account waiting to happen. What the candidate typed stays on
    the row for display; this form is only ever compared.
    """
    return email.strip().lower()


def supplied_token(headers: Mapping[str, str]) -> str:
    """The credential a request presented, from either accepted header."""
    lowered = {str(key).lower(): str(value) for key, value in headers.items()}
    token = lowered.get(TOKEN_HEADER, "")
    if token:
        return token
    scheme, _, credential = lowered.get(AUTHORIZATION_HEADER, "").partition(" ")
    if scheme.lower() == "bearer" and credential.strip():
        return credential.strip()
    return ""


class AccountsAuth(AuthProvider):
    """Per-user authentication: a shared token first, then a session.

    Accounts mode always requires a credential - there is no anonymous caller
    to serve, because a principal is either a real account or the shared-token
    bypass, and neither exists until it is presented.
    """

    def __init__(
        self,
        *,
        settings: AuthSettings,
        uow_factory: Callable[[], UnitOfWork] | None = None,
    ) -> None:
        self._settings = settings
        if uow_factory is None:
            # Imported here, not at module scope: `app.infrastructure.auth` is
            # imported by the API dependency layer, and pulling the database
            # engine into that import would make the loopback-only path pay
            # for a database it never opens.
            from app.infrastructure.db.uow import SqlAlchemyUnitOfWork

            uow_factory = SqlAlchemyUnitOfWork
        self._uow_factory: Callable[[], UnitOfWork] = uow_factory

    @property
    def is_token_required(self) -> bool:
        """Whether a request must authenticate. Accounts mode: always."""
        return True

    async def authenticate(self, headers: dict[str, str]) -> Principal | None:
        """Resolve the request to a principal, or refuse it.

        The shared token is tried first and compared in constant time, exactly
        as `LocalSingleUserAuth` does; anything else is treated as a session
        token. A missing credential and an unusable one are both a 401, but
        they are not the same sentence: nobody is signed in and somebody
        presented a token that no session answers to are different problems
        for the client to solve.
        """
        supplied = supplied_token(headers)
        if (
            supplied
            and self._settings.api_token
            # Encoded before comparing: `compare_digest` rejects a non-ASCII
            # `str`, and a token is not guaranteed to be ASCII.
            and hmac.compare_digest(
                supplied.encode("utf-8"), self._settings.api_token.encode("utf-8")
            )
        ):
            return _local_principal()
        if not supplied:
            raise AuthenticationError(
                "authentication is required for this endpoint",
                prompt=(
                    "Sign in, then send the session token in the "
                    f"{TOKEN_HEADER} header or as an Authorization bearer token."
                ),
            )
        return await self._session_principal(supplied)

    async def _session_principal(self, token: str) -> Principal:
        """The principal a session token belongs to, or a refusal.

        Unknown digest, revoked session, expired session, and a deleted or
        deactivated account all refuse identically: a caller probing tokens
        must not be able to tell those apart.
        """
        async with self._uow_factory() as uow:
            users = uow.repositories.users
            session = await users.get_session(hash_token(token))
            now = datetime.now(UTC)
            if session is None or session.revoked_at is not None or session.expires_at <= now:
                raise _invalid_session()
            user = await users.get_user(session.user_id)
            if user is None or not user.is_active or user.candidate_id is None:
                raise _invalid_session()
            return Principal(
                candidate_id=CandidateId(user.candidate_id),
                user_id=str(user.id),
                is_local=False,
            )

    def __repr__(self) -> str:
        # No settings and no secrets: the api_token and the session TTL are
        # deployment configuration, not something a log line needs.
        return f"<AccountsAuth provider=accounts required={self.is_token_required}>"


# --- account operations -----------------------------------------------------


async def register_account(
    *,
    uow: UnitOfWork,
    settings: AuthSettings,
    email: str,
    password: str,
    display_name: str | None,
) -> tuple[UserAccount, str]:
    """Create an account and its first session.

    Registration is open while `users` is empty - a deployment with no
    accounts has nobody to lock out, and refusing the first sign-up would
    leave it permanently unusable - and afterwards only while
    `registration_open`. The password floor is checked first: a short
    password is a misconfiguration of the request, and telling the caller
    about it costs nothing that registration does not already disclose.
    """
    if len(password) < settings.min_password_length:
        raise PermanentError(
            f"a password must be at least {settings.min_password_length} characters long"
        )
    users = uow.repositories.users
    if await users.count_users() > 0 and not settings.registration_open:
        AUTH_LOGIN_FAILURES.labels(reason="registration_closed").inc()
        raise BlockedError(
            "registration is closed on this deployment",
            rule="registration_closed",
        )
    user = await users.create_user(
        email=normalise_email(email),
        password_hash=hash_password(password),
        display_name=(display_name.strip() or None) if display_name else None,
    )
    token = await _issue_session(uow, user=user, settings=settings)
    await uow.commit()
    return user, token


async def login_account(
    *,
    uow: UnitOfWork,
    settings: AuthSettings,
    email: str,
    password: str,
) -> tuple[UserAccount, str]:
    """Exchange an email and password for a session.

    Every failure is the same 401 with the same sentence. Whether an address
    is registered, whether that account has a password at all, and whether it
    has been deactivated are all the same answer - "no" - because a different
    one for each would turn this endpoint into an account-existence oracle.
    """
    user = await uow.repositories.users.get_user_by_email(normalise_email(email))
    try:
        # Verified against the account's own hash, or against the no-account
        # digest when the email is unknown: the two cost the same to answer,
        # so neither is distinguishable by timing either.
        verify_password(password, user.password_hash if user is not None else None)
    except AuthenticationError:
        AUTH_LOGIN_FAILURES.labels(reason="invalid_credentials").inc()
        raise
    if user is None or not user.is_active:
        # `user is None` cannot happen - a hash no account holds cannot verify
        # - but the type checker cannot see that, and a deactivated account
        # must fail exactly like a wrong password rather than announce itself.
        AUTH_LOGIN_FAILURES.labels(reason="invalid_credentials").inc()
        raise invalid_credentials_error()
    token = await _issue_session(uow, user=user, settings=settings)
    await uow.commit()
    return user, token


async def logout_session(*, uow: UnitOfWork, token: str) -> None:
    """Revoke the session the presented token belongs to.

    A token no session answers to revokes nothing: the shared API token, and
    anything else that is not a session, has no row to mark. Saying so would
    tell a caller something about a credential they did not successfully
    present, and a logout is not the place to start confirming tokens.
    """
    await uow.repositories.users.revoke_session(hash_token(token), revoked_at=datetime.now(UTC))
    await uow.commit()


# --- helpers -----------------------------------------------------------------


async def _issue_session(uow: UnitOfWork, *, user: UserAccount, settings: AuthSettings) -> str:
    """Mint a session token for `user` and return it once."""
    token = generate_token()
    await uow.repositories.users.create_session(
        user_id=user.id,
        token_hash=hash_token(token),
        expires_at=datetime.now(UTC) + timedelta(hours=settings.session_ttl_hours),
    )
    return token


def _local_principal() -> Principal:
    """The single local candidate, for the shared-token bypass."""
    return Principal(candidate_id=DEFAULT_CANDIDATE_ID, is_local=True)


def _invalid_session() -> AuthenticationError:
    return AuthenticationError(
        "the session is not valid",
        prompt="Sign in again to continue.",
    )


__all__ = [
    "AUTHORIZATION_HEADER",
    "AccountsAuth",
    "AuthSession",
    "UserAccount",
    "login_account",
    "logout_session",
    "normalise_email",
    "register_account",
    "supplied_token",
]
