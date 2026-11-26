"""Inspect FastAPI's effective registered operations without replacing its routing."""

from collections import Counter

from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts


def collect_route_inventory(app: FastAPI) -> list[dict[str, str]]:
    registered = [
        (context.path, method, context.route)
        for context in iter_route_contexts(app.routes)
        if isinstance(context.route, APIRoute) and context.route.include_in_schema
        for method in (context.route.methods or set())
    ]
    duplicates = [
        pair for pair, count in Counter((p, m) for p, m, _ in registered).items() if count > 1
    ]
    if duplicates:
        raise ValueError(f"Duplicate registered API operations: {duplicates}")
    explicit_ids = [route.operation_id for _, _, route in registered if route.operation_id]
    if len(explicit_ids) != len(set(explicit_ids)):
        raise ValueError("Duplicate operation IDs")
    schema = app.openapi()
    result = [
        {
            "path": path,
            "method": method,
            "operation_id": schema["paths"][path][method.lower()]["operationId"],
            "handler": f"{route.endpoint.__module__}.{route.endpoint.__qualname__}",
        }
        for path, method, route in registered
    ]
    if len({item["operation_id"] for item in result}) != len(result):
        raise ValueError("Duplicate operation IDs")
    return sorted(result, key=lambda item: (item["path"], item["method"]))
