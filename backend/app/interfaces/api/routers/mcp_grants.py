"""Account-authenticated OAuth client consent, separate from hosted tool access."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.application.capabilities.external import ToolError
from app.infrastructure.auth.mcp_oidc import OidcTokenVerifier
from app.infrastructure.db.engine import get_session_factory
from app.infrastructure.db.repositories.sql.mcp_grants import SqlGrantStore
from app.interfaces.api.routers.deps import Depends_principal

router = APIRouter(prefix="/mcp/grants", tags=["mcp"])


def get_grant_store() -> SqlGrantStore:
    return SqlGrantStore(get_session_factory())


def grant_store(request: Request) -> SqlGrantStore:
    factory = request.app.dependency_overrides.get(get_grant_store, get_grant_store)
    result: SqlGrantStore = factory()
    return result


def token_verifier(request: Request) -> OidcTokenVerifier:
    verifier: OidcTokenVerifier | None = getattr(request.app.state, "mcp_token_verifier", None)
    if verifier is None:
        raise HTTPException(404, "Not Found")
    return verifier


class LinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scopes: list[str] = Field(min_length=1, max_length=30)
    expires_in_days: int = Field(default=7, ge=1, le=30)


@router.post("")
async def link_client(
    body: LinkRequest,
    request: Request,
    proof: Annotated[str, Header(alias="X-MCP-Link-Token", max_length=16384)],
    principal: Any = Depends_principal,
) -> dict[str, object]:
    config = request.app.state.settings.mcp_server
    if not config.enabled or not config.hosted_enabled:
        raise HTTPException(404, "Not Found")
    try:
        identity = await token_verifier(request).verify(proof)
        allowed = frozenset(body.scopes) & frozenset(config.scopes) & identity.scopes
        if not allowed or allowed != frozenset(body.scopes):
            raise HTTPException(403, "Requested scopes exceed the token or deployment grant.")
        grant = await grant_store(request).link(
            str(principal.candidate_id),
            identity,
            allowed,
            datetime.now(UTC) + timedelta(days=body.expires_in_days),
        )
    except ToolError as exc:
        raise HTTPException(403, "The token cannot be linked to this account.") from exc
    return grant.view()


@router.get("")
async def list_grants(request: Request, principal: Any = Depends_principal) -> dict[str, object]:
    return {
        "grants": [
            row.view() for row in await grant_store(request).list(str(principal.candidate_id))
        ]
    }


@router.delete("/{grant_id}")
async def revoke_grant(
    grant_id: str,
    request: Request,
    principal: Any = Depends_principal,
) -> dict[str, object]:
    if not await grant_store(request).revoke(str(principal.candidate_id), grant_id):
        raise HTTPException(404, "Not Found")
    return {"revoked": True}
