"""Authentication endpoints (the accounts contract).

Four routes, and only three of them require a credential:

* `GET /api/auth/session` never does. It answers the question the frontend
  asks on boot - may I work, and as whom - so a loopback install with no
  token keeps working untouched, and an accounts install learns that it has
  to send the user to a sign-in form.
* `POST /api/auth/register`, `/login` and `/logout` are the session
  lifecycle. The token is returned exactly once, in the response to a
  successful register or login, and is never echoed anywhere else.

Every failure propagates rather than being caught here: the handlers in
`middleware/errors.py` turn the domain's taxonomy into `application/problem+json`
bodies carrying a trace id, and a 401 for a refused sign-in is the same 401 a
protected route returns. Nothing in this module logs or returns a password,
and no error body carries the token.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import cast

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

from app.config.settings import Settings
from app.domain.common.errors import AuthenticationError, BlockedError
from app.domain.ports import Principal, UnitOfWork
from app.infrastructure.auth.accounts import (
    UserAccount,
    login_account,
    logout_session,
    register_account,
    supplied_token,
)
from app.infrastructure.auth.local_single_user import normalize_headers
from app.infrastructure.db.uow import SqlAlchemyUnitOfWork
from app.interfaces.api.routers.deps import Depends_principal

router = APIRouter(prefix="/auth", tags=["auth"])


async def get_uow() -> AsyncIterator[UnitOfWork]:
    """FastAPI dependency: one transaction per request."""
    async with SqlAlchemyUnitOfWork() as uow:
        yield uow


#: The UoW dependency, hoisted to a module-level singleton: a `Depends(...)`
#: call in an argument default would trip B008.
_uow_dependency = Depends(get_uow)


class SessionResponse(BaseModel):
    """The client's view of the current authentication state.

    `mode` is the configured provider, `required` says whether a credential is
    needed at all, and `authenticated` says whether the one presented worked.
    `token` is present only in the response to a successful register or login:
    sign-in is the one moment the token exists outside the database.
    """

    mode: str
    required: bool
    authenticated: bool
    candidate_id: str | None = None
    display_name: str | None = None
    token: str | None = None


class RegisterRequest(BaseModel):
    """The registration form."""

    email: str = Field(min_length=3, max_length=320)
    #: Bounded only to keep an absurd request off the hasher; the length floor
    #: the deployment enforces is `min_password_length`, applied where the
    #: account is created rather than in the schema.
    password: str = Field(min_length=1, max_length=1024)
    display_name: str | None = Field(default=None, max_length=120)

    @field_validator("email")
    @classmethod
    def _email_shape(cls, value: str) -> str:
        """A usable address, or a 422 naming the field.

        Deliberately loose: no deliverability check, because a regex strict
        enough to validate an address is a regex strict enough to reject valid
        ones. What actually matters is the duplicate check at registration.
        """
        address = value.strip()
        local, separator, domain = address.partition("@")
        if not separator or not local or not domain:
            raise ValueError("an email address must look like name@example.com")
        return address


class LoginRequest(BaseModel):
    """The sign-in form."""

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1024)


@router.get(
    "/session",
    response_model=SessionResponse,
    summary="The authentication state of this deployment and caller",
)
async def read_session(request: Request) -> SessionResponse:
    """Report whether the caller may work, and as whom.

    Never requires auth, because this is what an unauthenticated client calls
    to find out that it must sign in. A refused credential is reported as
    `authenticated: false` rather than raised, so the question always has an
    answer; anything else - a repository failure, say - still propagates.
    """
    settings = _settings_of(request)
    auth = request.app.state.auth
    principal: Principal | None = None
    try:
        principal = await auth.authenticate(normalize_headers(request.headers))
    except AuthenticationError:
        principal = None
    return SessionResponse(
        mode=settings.auth.provider,
        required=auth.is_token_required,
        authenticated=principal is not None,
        # `display_name` is not part of a `Principal`, so a reloaded page
        # learns the candidate id but not the name; register and login both
        # answer with the name, since they know the account they just made.
        candidate_id=None if principal is None else str(principal.candidate_id),
        display_name=None,
    )


@router.post(
    "/register",
    response_model=SessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an account and start its first session",
)
async def register(
    payload: RegisterRequest,
    request: Request,
    uow: UnitOfWork = _uow_dependency,
) -> SessionResponse:
    """Register, and return the session token exactly once.

    Accounts mode only: `local_single_user` resolves every request to the same
    local candidate, so an account created there would own a profile nothing
    else in the deployment can see, and the answer to "may I register?" is a
    refusal that says which mode to switch to rather than a silent orphan.

    The first account on a deployment is always allowed - there is nobody to
    lock out yet - and every account after it only while
    `APP_AUTH__REGISTRATION_OPEN`. A closed registration is a 403 carrying
    `rule: "registration_closed"`, and an address already registered is a 422
    that says exactly that, because registration is the one place that may.
    """
    settings = _settings_of(request)
    if settings.auth.provider != "accounts":
        raise BlockedError(
            "account registration needs APP_AUTH__PROVIDER=accounts",
            rule="registration_not_enabled",
        )
    user, token = await register_account(
        uow=uow,
        settings=settings.auth,
        email=payload.email,
        password=payload.password,
        display_name=payload.display_name,
    )
    return _session_response(settings, user=user, token=token)


@router.post(
    "/login",
    response_model=SessionResponse,
    summary="Exchange an email and password for a session",
)
async def login(
    payload: LoginRequest,
    request: Request,
    uow: UnitOfWork = _uow_dependency,
) -> SessionResponse:
    """Sign in.

    Every failure is the same 401 with the same message: whether an address is
    registered is not this endpoint's to disclose, so a wrong password, an
    unknown email and a deactivated account are one answer.
    """
    settings = _settings_of(request)
    user, token = await login_account(
        uow=uow,
        settings=settings.auth,
        email=payload.email,
        password=payload.password,
    )
    return _session_response(settings, user=user, token=token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the presented session",
)
async def logout(
    request: Request,
    # The dependency is the gate: the principal it resolves is not needed,
    # because the session this request presented is the one being revoked.
    principal: Principal = Depends_principal,  # noqa: ARG001
    uow: UnitOfWork = _uow_dependency,
) -> Response:
    """Revoke the session this request presented.

    Auth-required like every other protected route, so a caller with no
    credential - or one no session answers to - is refused with the same 401 a
    read gives, which is also why this route cannot be used to discover which
    tokens are live. What it does revoke is the session the credential
    resolved to; the shared API token resolves to a principal with no session
    row, so it revokes nothing and still answers 204.
    """
    token = supplied_token(normalize_headers(request.headers))
    if token:
        await logout_session(uow=uow, token=token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _settings_of(request: Request) -> Settings:
    """The settings this app was built with, read off `app.state`.

    `create_app` puts them there, and a router mounted without it is a
    programming error; the cast is the boundary, because `app.state` is typed
    as `Any` and nothing else is.
    """
    return cast(Settings, request.app.state.settings)


def _session_response(settings: Settings, *, user: UserAccount, token: str) -> SessionResponse:
    return SessionResponse(
        mode=settings.auth.provider,
        # A caller holding a token just signed in, and sign-in only exists
        # where a credential is required.
        required=True,
        authenticated=True,
        candidate_id=user.candidate_id,
        display_name=user.display_name,
        token=token,
    )


__all__ = ["get_uow", "router"]
