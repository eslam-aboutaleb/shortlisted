"""Shared fixtures for the contract suites.

**A contract suite must run with nothing installed.** No container, no network,
no mail server, no Bot API. The implementations are driven entirely through the
transports Plan 14 made injectable - `httpx.MockTransport` for the Bot API and
the `connect` callable for SMTP - so a suite that needs a real dependency
belongs in `tests/integration/`, not here.

To keep that honest rather than aspirational, `_no_outbound_socket` is
autouse for this directory: any attempt to connect fails the test that made
it. Without the guard, a channel that quietly stopped using its injected
transport would still be green until somebody ran it with credentials.
"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

#: This suite's own directory. The guard has to check it explicitly:
#: pytest applies a directory conftest's autouse fixtures to every test
#: collected in the same process, not only to the tests under the
#: conftest's directory. Without this check the patch below also covers
#: the ATS adapter unit tests, which connect to the local fake ATS over
#: loopback and would be refused as though they were a contract test
#: reaching a real provider.
_THIS_DIR = Path(__file__).resolve().parent


@pytest.fixture(autouse=True)
def _no_outbound_socket(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail any test in this directory that tries to open a connection.

    The Python-level connect entry points are patched rather than the
    socket constructor, so the event loop's own self-pipe - which is a
    `socketpair`, not a connection - is unaffected.
    """
    if not Path(request.node.fspath).resolve().is_relative_to(_THIS_DIR):
        return

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError(
            "a contract test opened a network connection. Contract suites run "
            "against injected transports only; anything needing a real server "
            "belongs in tests/integration/."
        )

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse, raising=False)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse, raising=False)
