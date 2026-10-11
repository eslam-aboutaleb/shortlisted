"""Authentication providers, and the factory that picks one.

`APP_AUTH__PROVIDER` names the provider, and this module is the only place
that name is turned into an object: `create_app` asks for an `AuthProvider`
and never learns which implementation it was handed. The default stays
`LocalSingleUserAuth` - a loopback install with no token needs no accounts -
so nothing about the existing deployment changes until someone opts in.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from app.config.settings import Settings
from app.domain.ports import AuthProvider
from app.infrastructure.auth.accounts import AccountsAuth
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth

if TYPE_CHECKING:
    from app.domain.ports import UnitOfWork


def build_auth_provider(
    settings: Settings,
    *,
    uow_factory: Callable[[], UnitOfWork] | None = None,
) -> AuthProvider:
    """The configured auth provider.

    `uow_factory` is how the accounts provider reaches the database, and it is
    a parameter so a test can bind it to an in-memory UnitOfWork; production
    leaves it at the SQLAlchemy default. `LocalSingleUserAuth` needs neither a
    database nor a factory - it compares one configured string - which is why
    it stays the default and the accounts mode is the thing that has to ask.
    """
    auth = settings.auth
    if auth.provider == "accounts":
        return AccountsAuth(settings=auth, uow_factory=uow_factory)
    return LocalSingleUserAuth(api_token=auth.api_token, require_token=auth.require_token)


__all__ = ["AccountsAuth", "LocalSingleUserAuth", "build_auth_provider"]
