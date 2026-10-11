"""Local single-user authentication.

v1 is local-first: one candidate, a loopback-bound API, and an optional shared
token. This is deliberately not a security perimeter against a determined local
user; it exists so that a browser tab on another site cannot drive this API
through the loopback interface, and so the `AuthProvider` port has a real
implementation an OIDC adapter can replace later.
"""

from __future__ import annotations

import hmac
from typing import Any

from app.config.settings import ConfigurationError
from app.domain.common.errors import AuthenticationError
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.ports import AuthProvider, Principal

# The request header that carries the token, not a secret itself.
TOKEN_HEADER = "x-api-token"  # noqa: S105


class LocalSingleUserAuth(AuthProvider):
    """The only candidate, optionally behind a shared token."""

    def __init__(
        self,
        *,
        api_token: str = "",
        require_token: bool = False,
        candidate_id: str = DEFAULT_CANDIDATE_ID,
    ) -> None:
        self._api_token = api_token
        self._require_token = require_token
        if require_token and not api_token:
            # Fail at startup, not at the first request: a token that was asked
            # for and never supplied is a misconfiguration, and honouring it
            # here means nothing runs with the flag set and no authentication.
            raise ConfigurationError(
                "APP_AUTH__REQUIRE_TOKEN=true requires APP_AUTH__API_TOKEN to be set"
            )
        self._candidate_id = candidate_id

    @property
    def is_token_required(self) -> bool:
        """Whether a request must carry the token.

        A configured token is always enforced, even if `require_token` is
        false: leaving it inert after setting it would be a surprise. The flag
        itself is enforced by being impossible to set without a token.
        """
        return self._require_token or bool(self._api_token)

    async def authenticate(self, headers: dict[str, str]) -> Principal | None:
        if not self.is_token_required:
            return self._principal()

        lowered = {key.lower(): value for key, value in headers.items()}
        supplied = lowered.get(TOKEN_HEADER, "")
        if not supplied:
            # A 401, not a 409: an anonymous request is not a paused run, and
            # the client must send the user to a sign-in rather than wait.
            raise AuthenticationError(
                "an API token is required for this endpoint",
                prompt=f"Send the token in the {TOKEN_HEADER} header.",
            )
        # Constant-time compare: a length-or-content oracle on a shared secret
        # is a real, if minor, weakness.
        if not hmac.compare_digest(supplied, self._api_token):
            raise AuthenticationError(
                "the supplied API token is not valid",
                prompt="Check the token in your .env against the request.",
            )
        return self._principal()

    def _principal(self) -> Principal:
        return Principal(
            candidate_id=self._candidate_id,  # type: ignore[arg-type]
            is_local=True,
        )

    def __repr__(self) -> str:
        # Never include the token itself.
        return f"<LocalSingleUserAuth required={self.is_token_required}>"


def normalize_headers(raw: Any) -> dict[str, str]:
    """Flatten a Starlette Headers object (or mapping) to a plain dict."""
    if hasattr(raw, "items"):
        return {str(k): str(v) for k, v in raw.items()}
    return dict(raw or {})


__all__ = ["TOKEN_HEADER", "LocalSingleUserAuth", "normalize_headers"]
