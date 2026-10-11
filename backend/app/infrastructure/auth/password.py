"""Password hashing for the accounts provider.

v1 is local-first with one candidate, so the password store exists for the
deployment that opts into `APP_AUTH__PROVIDER=accounts` rather than for the
default install. argon2id is the algorithm that mode is built on, and the
verification rule matters more than the algorithm: `verify` raises
`AuthenticationError` instead of returning a boolean.

A boolean return invites the caller to distinguish "no such hash" from "wrong
password", and that distinction is the oracle an online guessing attack needs
- so the only verdict this module can produce is "not authenticated". A stored
hash that is malformed is a different thing entirely: that is a server fault,
so `argon2.exceptions.InvalidHashError` propagates rather than being dressed
up as a 401 that blames the person signing in.

Hashing runs inline rather than in a worker thread. Argon2id's default
parameters cost tens of milliseconds, and both callers - registration and
sign-in - are rare, human-paced actions on a loopback-bound API, so the
simplicity is worth more than the throughput of a thread pool.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Final

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.domain.common.errors import AuthenticationError

#: Verified in place of a missing account's hash. Without it, a sign-in
#: attempt for an unknown email would return before hashing anything and the
#: response time would say "no such user" as plainly as a message could.
#: Lazily built: a deployment that never enables accounts mode never pays for
#: it.
_NO_ACCOUNT_PASSWORD: Final[str] = "an-unknown-account-has-no-password"  # noqa: S105 - a dummy, never a real secret


@lru_cache(maxsize=1)
def _hasher() -> PasswordHasher:
    """One hasher per process; its parameters are fixed, so it is reusable."""
    return PasswordHasher()


@lru_cache(maxsize=1)
def _no_account_hash() -> str:
    """A hash no account can hold, for the unknown-email path."""
    return hash_password(_NO_ACCOUNT_PASSWORD)


def hash_password(password: str) -> str:
    """The argon2id digest to store. The password itself is never kept."""
    return _hasher().hash(password)


def invalid_credentials_error() -> AuthenticationError:
    """The one sign-in failure.

    Unknown email, wrong password, an account with no password and a
    deactivated account all raise this same error, because the differences
    between them are exactly the information an account-existence oracle is
    built out of.
    """
    return AuthenticationError(
        "the email or password is not correct",
        prompt="Check both and try again, or register a new account.",
    )


def verify_password(password: str, password_hash: str | None) -> None:
    """Authenticate `password` against a stored hash.

    Returns normally on a match and raises `AuthenticationError` on every kind
    of mismatch - a wrong password, or a hash that is `None` because the
    account has none (an external-subject row awaiting an OIDC link). Both are
    "this credential does not work", and a caller must not be able to tell
    them apart.
    """
    try:
        _hasher().verify(password_hash or _no_account_hash(), password)
    except VerifyMismatchError as exc:
        raise invalid_credentials_error() from exc


__all__ = ["hash_password", "invalid_credentials_error", "verify_password"]
