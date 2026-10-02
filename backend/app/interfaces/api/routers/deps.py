"""Shared FastAPI dependencies."""

from app.infrastructure.auth.local_single_user import normalize_headers

__all__ = ["normalize_headers"]
