"""The documented API must match actual FastAPI handlers, including lazy routers."""

from collections import Counter

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts

from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.app import create_app

pytestmark = pytest.mark.unit


def operations(app):
    return [
        (context.path, method, context.route)
        for context in iter_route_contexts(app.routes)
        if isinstance(context.route, APIRoute)
        for method in context.route.methods
        if context.route.include_in_schema
    ]


def assert_unique_operations(app):
    duplicates = [
        key
        for key, count in Counter(
            (path, method) for path, method, _ in operations(app)
        ).items()
        if count > 1
    ]
    assert not duplicates, f"Duplicate registered API operations: {duplicates}"


def test_no_duplicate_verb_paths(settings):
    assert_unique_operations(create_app(settings=settings, sources=SourceRegistry()))


def test_no_duplicate_operation_ids(settings):
    app = create_app(settings=settings, sources=SourceRegistry())
    schema = app.openapi()
    ids = [
        operation["operationId"]
        for item in schema["paths"].values()
        for method, operation in item.items()
        if method in {"get", "put", "post", "delete", "patch", "options", "head"}
    ]
    assert len(ids) == len(set(ids))
    for path, method, route in operations(app):
        assert callable(route.endpoint)
        assert "operationId" in schema["paths"][path][method.lower()]


def test_no_unintentional_501_scaffold(settings):
    app = create_app(settings=settings, sources=SourceRegistry())
    assert not [
        (path, method)
        for path, method, route in operations(app)
        if "scaffold" in route.tags
    ]


def test_stale_scaffold_declaration_is_detected():
    app = FastAPI()

    @app.get("/api/resumes")
    async def real():
        return []

    @app.get("/api/resumes", tags=["scaffold"])
    async def stale():
        return []

    with pytest.raises(AssertionError, match="Duplicate registered API operations"):
        assert_unique_operations(app)


def test_inventory_names_every_documented_handler_and_matches_published_contract(
    settings,
):
    import json
    from pathlib import Path

    from app.interfaces.api.route_inventory import collect_route_inventory

    inventory = collect_route_inventory(
        create_app(settings=settings, sources=SourceRegistry())
    )
    assert all(item["handler"].startswith("app.") for item in inventory)
    published = Path(__file__).resolve().parents[2] / "docs/api/route-inventory.json"
    assert inventory == json.loads(published.read_text())


def test_explicit_duplicate_operation_ids_are_rejected():
    from app.interfaces.api.route_inventory import collect_route_inventory

    app = FastAPI()

    @app.get("/one", operation_id="same")
    async def one():
        return {}

    @app.get("/two", operation_id="same")
    async def two():
        return {}

    with pytest.raises(ValueError, match="Duplicate operation IDs"):
        collect_route_inventory(app)
