"""Declarative base and naming convention.

Every constraint and index is explicitly named. Postgres auto-names are
unstable, so a migration that references one by guess breaks; and the Phase 1
integration test asserts constraint *existence by name*, which is only
possible if the names are ours.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# Deterministic constraint names: <table>_<constraint>_<suffix>. Long enough to
# be descriptive, short enough that Postgres's 63-byte identifier limit is not
# a problem.
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base for every ORM model."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    def __repr__(self) -> str:
        pk = getattr(self, "id", None)
        return f"<{type(self).__name__} id={pk!r}>"


__all__ = ["NAMING_CONVENTION", "Base"]


def fk_constraint_name(table: str, column: str, referred: str) -> str:
    """Explicit FK name, for use inside ``ForeignKey(..., name=...)``."""
    return f"fk_{table}_{column}_{referred}"


def check_constraint_name(table: str, label: str) -> str:
    return f"ck_{table}_{label}"


def index_name(table: str, *columns: str) -> str:
    return "ix_" + table + "_" + "_".join(columns)


def unique_constraint_name(table: str, *columns: str) -> str:
    return "uq_" + table + "_" + "_".join(columns)


def any_metadata() -> Any:  # pragma: no cover - convenience for tooling
    return Base.metadata
