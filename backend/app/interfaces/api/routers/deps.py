"""Shared FastAPI dependencies."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Request

from app.domain.ports import AuthProvider
from app.infrastructure.auth.local_single_user import normalize_headers


async def get_principal(request: Request) -> Any:
    """FastAPI dependency: the authenticated candidate."""
    auth: AuthProvider = request.app.state.auth
    principal = await auth.authenticate(normalize_headers(request.headers))
    if principal is None:
        from app.domain.common.errors import NeedsUserActionError

        raise NeedsUserActionError("authentication required")
    request.state.candidate_id = principal.candidate_id
    return principal


Depends_principal = Depends(get_principal)

__all__ = ["Depends_principal", "get_principal", "normalize_headers"]
