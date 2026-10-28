"""Trusted execution context, shared by nested model calls and embeddings."""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from inspect import signature

from app.domain.llm_budget import BudgetScope

current_budget_scope: ContextVar[BudgetScope | None] = ContextVar("llm_budget_scope", default=None)


def budgeted_worker[**P, R](function: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Bind trusted queue identifiers and restore context between deliveries."""

    @wraps(function)
    async def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        bound = signature(function).bind(*args, **kwargs).arguments
        request = bound.get("request")
        candidate = getattr(request, "candidate_id", bound.get("candidate_id"))
        scope = BudgetScope(
            str(candidate),
            str(
                bound.get("batch_run_id")
                or bound.get("run_id")
                or getattr(request, "run_key", "worker")
            ),
            getattr(request, "application_id", None),
        )
        token = current_budget_scope.set(scope)
        try:
            return await function(*args, **kwargs)
        finally:
            current_budget_scope.reset(token)

    return wrapped


def budgeted_application[**P, R](function: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Keep all planner/reviewer/embedding calls within one application cap."""

    @wraps(function)
    async def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        from dataclasses import replace

        application_id = signature(function).bind(*args, **kwargs).arguments.get("application_id")
        previous = current_budget_scope.get()
        if previous is None or application_id is None:
            return await function(*args, **kwargs)
        token = current_budget_scope.set(replace(previous, application_id=str(application_id)))
        try:
            return await function(*args, **kwargs)
        finally:
            current_budget_scope.reset(token)

    return wrapped


@contextmanager
def operation_budget_scope(candidate_id: str, operation_id: str) -> Iterator[None]:
    token = current_budget_scope.set(BudgetScope(candidate_id, operation_id))
    try:
        yield
    finally:
        current_budget_scope.reset(token)
