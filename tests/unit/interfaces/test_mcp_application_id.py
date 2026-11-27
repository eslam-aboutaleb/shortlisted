"""A malformed application id is not_found, never an internal error."""

from uuid import uuid4

import pytest

from app.application.capabilities.external import ErrorCode, ToolError
from app.interfaces.api.routers.mcp_facade import _application_id


def test_valid_uuid_passes_through() -> None:
    value = str(uuid4())
    assert str(_application_id({"application_id": value})) == value


@pytest.mark.parametrize("raw", ["nope", "", "123", "../../etc"])
def test_malformed_id_is_not_found(raw: str) -> None:
    with pytest.raises(ToolError) as exc:
        _application_id({"application_id": raw})
    assert exc.value.code == ErrorCode.NOT_FOUND
