"""SQL account and session store for the accounts auth provider.

Two tables in one transaction: `users` carries the argon2id digest, and
`auth_sessions` carries the digests of the tokens issued against it. Both
belong to accounts mode - a shared API token needs no row at all - so this
repository is only ever constructed by that mode.

The digest, never the credential, crosses this boundary: `create_user` takes a
hash the caller has already computed, and `get_session` looks a token up by
its digest. A caller holding a raw token cannot name it in a repository call
by accident.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.common.errors import PermanentError
from app.infrastructure.auth.accounts import AuthSession, UserAccount
from app.infrastructure.db.models import AuthSession as AuthSessionModel
from app.infrastructure.db.models import CandidateProfile as CandidateProfileModel
from app.infrastructure.db.models import User as UserModel


class SqlUserRepository:
    """Postgres-backed `users` and `auth_sessions` store."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def count_users(self) -> int:
        """How many accounts exist. The first-run check's only question."""
        result = await self._session.execute(select(func.count()).select_from(UserModel))
        return int(result.scalar_one())

    async def get_user_by_email(self, email: str) -> UserAccount | None:
        row = (
            await self._session.execute(
                select(UserModel).where(UserModel.external_subject == email)
            )
        ).scalar_one_or_none()
        return None if row is None else _account_of(row)

    async def get_user(self, user_id: uuid.UUID) -> UserAccount | None:
        row = await self._session.get(UserModel, user_id)
        return None if row is None else _account_of(row)

    async def create_user(
        self,
        *,
        email: str,
        password_hash: str | None,
        display_name: str | None,
    ) -> UserAccount:
        """Insert an account and give it its own candidate id.

        The flush is what makes the unique constraint answerable here rather
        than at commit: `external_subject` is unique, so a second registration
        with the same address is a typed `PermanentError` instead of a 500 from
        an `IntegrityError` nobody translated. This matches the in-memory
        repository's contract exactly.

        `candidate_id` is the account's own `str(id)`, written in the same
        transaction: every row this account writes is then scoped by a key that
        already exists, and no second id space is introduced.
        """
        row = UserModel(
            external_subject=email,
            display_name=display_name,
            password_hash=password_hash,
        )
        self._session.add(row)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise _already_registered(email) from error
        row.candidate_id = str(row.id)
        return _account_of(row)

    async def create_session(
        self,
        *,
        user_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
    ) -> None:
        """Record an issued session under its digest. Flushed at commit."""
        self._session.add(
            AuthSessionModel(user_id=user_id, token_hash=token_hash, expires_at=expires_at)
        )

    async def get_session(self, token_hash: str) -> AuthSession | None:
        row = (
            await self._session.execute(
                select(AuthSessionModel).where(AuthSessionModel.token_hash == token_hash)
            )
        ).scalar_one_or_none()
        return None if row is None else _session_of(row)

    async def revoke_session(self, token_hash: str, *, revoked_at: datetime) -> None:
        """Mark a session revoked. An unknown digest updates no row."""
        await self._session.execute(
            update(AuthSessionModel)
            .where(AuthSessionModel.token_hash == token_hash)
            .values(revoked_at=revoked_at)
        )

    async def link_profile(self, *, candidate_id: str, user_id: str) -> None:
        """Record the account that owns a profile row.

        The profile's identity is its `candidate_id`; the account that created
        it lives on the row's `user_id`. Both repositories keep their own
        tables, so the link is written from here rather than by widening the
        profile repository's `upsert` with a parameter exactly one caller has a
        reason to pass.

        Autoflush pushes the profile row written just before this statement, so
        the link can never be applied to a row the database has not seen.
        """
        owner = _owner_uuid(user_id)
        await self._session.execute(
            update(CandidateProfileModel)
            .where(CandidateProfileModel.candidate_id == candidate_id)
            .values(user_id=owner)
        )


def _account_of(row: UserModel) -> UserAccount:
    return UserAccount(
        id=uuid.UUID(str(row.id)),
        external_subject=str(row.external_subject),
        display_name=row.display_name,
        password_hash=row.password_hash,
        candidate_id=row.candidate_id,
        is_active=bool(row.is_active),
    )


def _session_of(row: AuthSessionModel) -> AuthSession:
    return AuthSession(
        id=uuid.UUID(str(row.id)),
        user_id=uuid.UUID(str(row.user_id)),
        token_hash=str(row.token_hash),
        expires_at=row.expires_at,
        revoked_at=row.revoked_at,
    )


def _owner_uuid(user_id: str) -> uuid.UUID:
    """The account id as a UUID, refusing anything that is not one.

    `user_id` arrives as the string form of a `users.id`; a value that is not
    a UUID is a misconfiguration rather than a bad credential, so it is
    reported as the permanent failure it is instead of surfacing as a driver
    error at commit.
    """
    try:
        return uuid.UUID(user_id)
    except ValueError as error:
        raise PermanentError(
            "the account id is not a UUID",
            details={"user_id": user_id},
        ) from error


def _already_registered(email: str) -> PermanentError:
    # The wording is deliberately the same as registration's own refusal: a
    # duplicate at flush is the same fact, and saying "an account already
    # exists" here would confirm what only registration may confirm.
    return PermanentError(
        "email already registered",
        details={"email": email},
    )


__all__ = ["SqlUserRepository"]
