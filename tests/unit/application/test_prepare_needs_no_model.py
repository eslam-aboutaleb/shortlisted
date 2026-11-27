"""prepare_application is host-evaluated: it must not require a model provider."""

from app.application.connections.availability import REQUIREMENTS
from app.domain.connections.capability import ServiceType


def test_prepare_application_needs_no_model_provider() -> None:
    assert "prepare_application" not in REQUIREMENTS


def test_no_preparation_tool_besides_rewrites_needs_a_model_for_the_default_path() -> None:
    needs_model = {
        name for name, (service, _) in REQUIREMENTS.items() if service is ServiceType.MODELS
    }
    assert "prepare_application" not in needs_model
