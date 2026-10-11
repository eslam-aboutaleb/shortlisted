"""In-memory account and session store — the unit-test double.

Same semantics as the SQL repository: `external_subject` is the dedup key and
a duplicate `create_user` is a `PermanentError`, an unknown digest revokes
nothing, and the profile link is written against the row the candidate
repositories hold. Both committed and staged rows are visible to a read,
because a transaction sees its own writes, and both are checked for the
duplicate, because two registrations inside one transaction must not both
land at commit.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, cast

from app.domain.common.errors import PermanentError
from app.infrastructure.auth.accounts import AuthSession, UserAccount
from app.infrastructure.db.repositories.in_memory._base import MemoryRepository

#: The table the candidate profile repositories write; this store only reads
#: and links it, so the name is the whole of the coupling.
_PROFILE_TABLE = "candidate_profiles"

_SESSION_TABLE = "auth_sessions"


class InMemoryUserRepository(MemoryRepository):
    """In-memory `users` and `auth_sessions` store over the shared session."""

    table = "users"

    async def count_users(self) -> int:
        return len(await self._visible())

    async def get_user_by_email(self, email: str) -> UserAccount | None:
        for row in await self._visible():
            if row.get("external_subject") == email:
                return _account_of(row)
        return None

    async def get_user(self, user_id: uuid.UUID) -> UserAccount | None:
        for row in await self._visible():
            if row.get("id") == str(user_id):
                return _account_of(row)
        return None

    async def create_user(
        self,
        *,
        email: str,
        password_hash: str | None,
        display_name: str | None,
    ) -> UserAccount:
        """Insert an account; a duplicate address is a `PermanentError`."""
        if await self.get_user_by_email(email) is not None:
            raise _already_registered(email)
        identifier = uuid.uuid4()
        account = UserAccount(
            id=identifier,
            external_subject=email,
            display_name=display_name,
            password_hash=password_hash,
            candidate_id=str(identifier),
            is_active=True,
        )
        self._session.stage(self.table, _to_row(account))
        return account

    async def create_session(
        self,
        *,
        user_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
    ) -> None:
        """Record an issued session under its digest."""
        self._session.stage(
            _SESSION_TABLE,
            {
                "id": str(uuid.uuid4()),
                "user_id": str(user_id),
                "token_hash": token_hash,
                "expires_at": expires_at,
                "revoked_at": None,
            },
        )

    async def get_session(self, token_hash: str) -> AuthSession | None:
        for row in await self._visible_rows(_SESSION_TABLE):
            if row.get("token_hash") == token_hash:
                return _session_of(row)
        return None

    async def revoke_session(self, token_hash: str, *, revoked_at: datetime) -> None:
        """Mark a session revoked. An unknown digest revokes nothing."""
        for row in await self._visible_rows(_SESSION_TABLE):
            if row.get("token_hash") == token_hash:
                row["revoked_at"] = revoked_at
                return

    async def link_profile(self, *, candidate_id: str, user_id: str) -> None:
        """Record the account that owns a profile row.

        The candidate profile rows are the same dicts the profile repository
        holds, so the link is visible to the next read without a second store.
        Staged rows come first: the profile this runs against was written
        earlier in the same transaction and has not committed yet.
        """
        for row in await self._visible_rows(_PROFILE_TABLE):
            if row.get("candidate_id") == candidate_id:
                row["user_id"] = user_id
                return

    async def _visible(self) -> list[dict[str, Any]]:
        return await self._visible_rows(self.table)

    async def _visible_rows(self, table: str) -> list[dict[str, Any]]:
        """Rows this transaction can see: staged first, then committed."""
        return self._staged(table) + self._session.committed_rows(table)

    def _staged(self, table: str) -> list[dict[str, Any]]:
        return list(self._session.pending.get(table, []))


def _to_row(account: UserAccount) -> dict[str, Any]:
    """The index fields plus the account itself, losslessly."""
    return {
        "id": str(account.id),
        "external_subject": account.external_subject,
        "display_name": account.display_name,
        "password_hash": account.password_hash,
        "candidate_id": account.candidate_id,
        "is_active": account.is_active,
        "account": account,
    }


def _account_of(row: dict[str, Any]) -> UserAccount:
    return cast(UserAccount, row["account"])


def _session_of(row: dict[str, Any]) -> AuthSession:
    return AuthSession(
        id=uuid.UUID(str(row["id"])),
        user_id=uuid.UUID(str(row["user_id"])),
        token_hash=str(row["token_hash"]),
        expires_at=row["expires_at"],
        revoked_at=row.get("revoked_at"),
    )


def _already_registered(email: str) -> PermanentError:
    # The same sentence the SQL repository raises, for the same reason: a
    # duplicate address is registration's fact to state, not anything else's.
    return PermanentError(
        "email already registered",
        details={"email": email},
    )


__all__ = ["InMemoryUserRepository"]
