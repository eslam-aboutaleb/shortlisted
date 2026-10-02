"""Pagination.

Cursor-based, not offset-based: application lists are append-heavy while they
are being processed, and an offset would let a row shift between pages and be
skipped or repeated. The cursor is an opaque, sortable token.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from datetime import datetime
from typing import TypeVar

from app.domain.common.errors import PermanentError
from app.domain.common.text_norm import stable_hash

T = TypeVar("T")

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 500


@dataclass(frozen=True, slots=True)
class Cursor:
    """Opaque position in a stable sort order."""

    created_at: datetime
    entity_id: str

    def encode(self) -> str:
        raw = f"{self.created_at.isoformat()}|{self.entity_id}".encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    @classmethod
    def decode(cls, token: str) -> Cursor:
        padded = token + "=" * (-len(token) % 4)
        try:
            raw = base64.urlsafe_b64decode(padded.encode()).decode()
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise PermanentError(f"malformed page cursor: {token!r}") from exc
        created_at, separator, entity_id = raw.partition("|")
        if not separator or not entity_id:
            raise PermanentError(f"malformed page cursor: {token!r}")
        try:
            return cls(created_at=datetime.fromisoformat(created_at), entity_id=entity_id)
        except ValueError as exc:
            raise PermanentError(f"malformed page cursor: {token!r}") from exc


@dataclass(frozen=True, slots=True)
class Page[T]:
    """One page of results plus the cursor for the next."""

    items: list[T]
    next_cursor: str | None
    has_more: bool

    def __iter__(self) -> object:
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)


def clamp_page_size(size: int | None) -> int:
    """Coerce a requested page size into the allowed range."""
    if size is None:
        return DEFAULT_PAGE_SIZE
    if size < 1:
        raise PermanentError(f"page size must be at least 1, got {size}")
    return min(size, MAX_PAGE_SIZE)


def dedupe_token(prefix: str, *parts: str) -> str:
    """Stable token for a logical operation, used as an idempotency key."""
    return f"{prefix}_{stable_hash(*parts, length=32)}"


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "Cursor",
    "Page",
    "clamp_page_size",
    "dedupe_token",
]
