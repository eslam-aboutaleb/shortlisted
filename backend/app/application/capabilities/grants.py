"""Explicit account links for externally authenticated OAuth clients."""

from dataclasses import dataclass
from datetime import UTC, datetime

from app.application.capabilities.external import ErrorCode, ToolError


@dataclass(frozen=True, slots=True)
class TokenIdentity:
    issuer: str
    subject: str
    client_id: str
    scopes: frozenset[str]
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ClientGrant:
    id: str
    candidate_id: str
    issuer: str
    subject: str
    client_id: str
    scopes: frozenset[str]
    expires_at: datetime
    revoked: bool = False

    def authorize(self, identity: TokenIdentity) -> frozenset[str]:
        if (
            self.revoked
            or min(self.expires_at, identity.expires_at) <= datetime.now(UTC)
            or (self.issuer, self.subject, self.client_id)
            != (identity.issuer, identity.subject, identity.client_id)
        ):
            raise ToolError(ErrorCode.FORBIDDEN, "The client grant is expired or revoked.")
        return self.scopes & identity.scopes

    def view(self) -> dict[str, object]:
        # The OIDC subject and token are never exposed by the grant management API.
        return {
            "id": self.id,
            "client_id": self.client_id,
            "scopes": sorted(self.scopes),
            "expires_at": self.expires_at.isoformat(),
            "revoked": self.revoked,
        }
