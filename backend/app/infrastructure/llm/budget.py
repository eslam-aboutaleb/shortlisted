"""Atomic PostgreSQL ledger. Every process locks the candidate before spending."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.application.connections.effective import resolve_connection
from app.config.settings import LLMBudgetSettings
from app.domain.common.errors import BlockedError
from app.domain.connections.capability import ServiceType
from app.domain.llm_budget import (
    BudgetExceeded,
    BudgetScope,
    CostQuote,
    PriceSchedule,
    PriceUnknown,
)
from app.infrastructure.db.models import LLMBudgetEntry as Entry
from app.infrastructure.db.repositories.sql.tool_connection import SqlToolConnectionRepository

#: How long an attempt with unknown usage is treated as possibly still
#: running. Past this window its reservation is history, not a lock.
STALE_UNKNOWN_CHARGE_AFTER: Final[timedelta] = timedelta(minutes=30)


class SqlBudgetLedger:
    def __init__(self, engine: AsyncEngine, limits: LLMBudgetSettings) -> None:
        self.engine = engine
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.limits = limits

    async def reserve(self, scope: BudgetScope, quote: CostQuote, key: str) -> str:
        denied: BlockedError | None = None
        entry_id = str(uuid.uuid4())
        async with self.sessions.begin() as session:
            # Transaction-level lock serializes both checks and insert across API
            # and worker processes. No process-local semaphore can provide this.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"llm-budget:{scope.candidate_id}"},
            )
            duplicate = await session.scalar(
                select(Entry.id).where(
                    Entry.candidate_id == scope.candidate_id, Entry.idempotency_key == key
                )
            )
            if duplicate:
                raise BlockedError(
                    "This model attempt was already reserved. Reconcile it before retrying.",
                    rule="LLM_ATTEMPT_REPLAY",
                )
            connection = await SqlToolConnectionRepository(session).get(
                ServiceType.MODELS, candidate_id=scope.candidate_id
            )
            decision = resolve_connection(connection, configured=True)
            if not decision.authorized:
                denied = BlockedError(
                    "Models are disabled for your account", rule=decision.reason or "POLICY_BLOCK"
                )
            # An attempt whose process died leaves its cost unknown. That row
            # must stay visible, but it may not block every later attempt for
            # the candidate: without a run id the check used to cover the whole
            # day, so one crash at 3pm stopped all model work until someone
            # edited the database. A live attempt is still blocked, by run id
            # or, without one, only while it is recent enough to be running.
            unresolved_predicate = (
                Entry.run_id == scope.run_id
                if scope.run_id
                else (Entry.billing_day == scope.day)
                & (Entry.created_at >= datetime.now(UTC) - STALE_UNKNOWN_CHARGE_AFTER)
            )
            unresolved = await session.scalar(
                select(Entry.id)
                .where(
                    Entry.candidate_id == scope.candidate_id,
                    Entry.model == quote.model,
                    Entry.state == "UNKNOWN_CHARGE",
                    unresolved_predicate,
                )
                .limit(1)
            )
            if unresolved and denied is None:
                denied = BlockedError(
                    "A prior provider attempt has unknown usage. "
                    "Reconcile it before retrying this run.",
                    rule="LLM_USAGE_UNCERTAIN",
                )
            scopes = [(Entry.billing_day == scope.day, self.limits.daily_usd, "daily")]
            if scope.run_id:
                scopes.append((Entry.run_id == scope.run_id, self.limits.per_run_usd, "run"))
            if scope.application_id:
                scopes.append(
                    (
                        Entry.application_id == scope.application_id,
                        self.limits.per_application_usd,
                        "application",
                    )
                )
            for predicate, cap, name in scopes:
                if denied:
                    break
                used = await session.scalar(
                    select(
                        func.coalesce(
                            func.sum(func.coalesce(Entry.actual_cost, Entry.quoted_max)), 0
                        )
                    ).where(
                        Entry.candidate_id == scope.candidate_id, Entry.state != "DENIED", predicate
                    )
                )
                try:
                    quote.check(Decimal(used or 0), cap, name)
                except BudgetExceeded as exc:
                    denied = exc
                    break
            session.add(
                Entry(
                    id=entry_id,
                    candidate_id=scope.candidate_id,
                    run_id=scope.run_id,
                    application_id=scope.application_id,
                    billing_day=scope.day,
                    idempotency_key=key,
                    model=quote.model,
                    price_version=quote.price_version,
                    quoted_max=quote.maximum,
                    actual_cost=None,
                    state="DENIED" if denied else "RESERVED",
                    reason=(denied.rule or denied.code) if denied else None,
                )
            )
        # Denials must commit rather than disappear in an exception rollback.
        if denied:
            raise denied
        return entry_id

    async def reconcile(self, reservation: str, actual: Decimal | None) -> None:
        async with self.sessions.begin() as session:
            row = await session.get(Entry, reservation, with_for_update=True)
            if row is None or row.state == "DENIED":
                raise BlockedError("Unknown model reservation.", rule="LLM_RESERVATION_INVALID")
            if row.state == "CHARGED":
                return
            row.actual_cost = actual
            row.state = "UNKNOWN_CHARGE" if actual is None else "CHARGED"

    async def deny(self, scope: BudgetScope, model: str, reason: str) -> None:
        async with self.sessions.begin() as session:
            session.add(
                Entry(
                    id=str(uuid.uuid4()),
                    candidate_id=scope.candidate_id,
                    run_id=scope.run_id,
                    application_id=scope.application_id,
                    billing_day=scope.day,
                    idempotency_key=str(uuid.uuid4()),
                    model=model,
                    price_version=None,
                    quoted_max=None,
                    actual_cost=None,
                    state="DENIED",
                    reason=reason,
                )
            )

    async def status(self, scope: BudgetScope) -> dict[str, Any]:
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(Entry).where(
                        Entry.candidate_id == scope.candidate_id, Entry.billing_day == scope.day
                    )
                )
            ).all()
        spent = sum(
            (row.actual_cost or Decimal(0) for row in rows if row.state == "CHARGED"), Decimal(0)
        )
        held = sum(
            (
                row.quoted_max or Decimal(0)
                for row in rows
                if row.state in {"RESERVED", "UNKNOWN_CHARGE"}
            ),
            Decimal(0),
        )
        reset = datetime.combine(scope.day + timedelta(days=1), datetime.min.time(), UTC)
        return {
            "currency": "USD",
            "billing_day": scope.day.isoformat(),
            "spent": str(spent),
            "reserved": str(held),
            "daily_limit": str(self.limits.daily_usd),
            "remaining": str(max(Decimal(0), self.limits.daily_usd - spent - held)),
            "next_reset": reset.isoformat(),
            "unknown_charges": sum(row.state == "UNKNOWN_CHARGE" for row in rows),
            "denials": sorted({row.reason for row in rows if row.reason}),
        }


def price_for(model: str, overrides: dict[str, dict[str, Decimal | str]]) -> PriceSchedule:
    configured = overrides.get(model)
    try:
        if configured is not None:
            return PriceSchedule(
                Decimal(str(configured["input_per_token"])),
                Decimal(str(configured["output_per_token"])),
                str(configured["version"]),
            )
        import litellm

        # LiteLLM ships a local pricing map. Unknown providers or partial price
        # entries are denied; no network pricing lookup is performed here.
        entry = litellm.model_cost.get(model) or litellm.model_cost.get(model.split("/", 1)[-1])
        if not entry:
            raise PriceUnknown()
        return PriceSchedule(
            Decimal(str(entry["input_cost_per_token"])),
            Decimal(str(entry.get("output_cost_per_token", 0))),
            "litellm-catalog-"
            + hashlib.sha256(str(sorted(entry.items())).encode()).hexdigest()[:16],
        )
    except (KeyError, ValueError, TypeError, ArithmeticError) as exc:
        raise PriceUnknown() from exc
