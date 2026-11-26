"""Print the API's registered verb/path/operation/handler inventory as JSON.

Run from the repository root with PYTHONPATH=backend and the project's configured
settings. This constructs the application without starting its lifespan or any
external provider transport.
"""

import json

from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.app import create_app
from app.interfaces.api.route_inventory import collect_route_inventory

if __name__ == "__main__":
    print(json.dumps(collect_route_inventory(create_app(sources=SourceRegistry())), indent=2))
