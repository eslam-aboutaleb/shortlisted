"""The application-layer infrastructure package.

Adapters that turn domain ports into persisted behaviour
live here: the state machine is the first. The package
exists so the import graph has a home for
`infrastructure -> application` adapters that are not
database repositories and not API surfaces.
"""

from app.infrastructure.application.state_machine import (
    ApplicationStateMachineAdapter,
)

__all__ = ["ApplicationStateMachineAdapter"]
