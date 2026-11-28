from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.domain.common.errors import PermanentError
from app.infrastructure.mcp.mail_search import McpMailSearch, parse_headers

SINCE = datetime(2026, 11, 28, 15, 0, tzinfo=UTC)


class Server:
    """Stands in for the MCP client at its boundary: records calls, replays replies."""

    def __init__(self, replies: dict[str, Any]) -> None:
        self.replies = replies
        self.calls: list[tuple[str, dict[str, Any], bool]] = []

    async def call_tool(self, name: str, arguments: dict[str, Any], *, is_read: bool = False):
        self.calls.append((name, arguments, is_read))
        return self.replies[name]


def adapter(server: Server) -> McpMailSearch:
    return McpMailSearch(server, search_tool="search_emails", read_tool="read_email")  # type: ignore[arg-type]


async def test_search_uses_the_read_tool_with_a_time_bound_and_parses_headers() -> None:
    server = Server(
        {
            "search_emails": {
                "messages": [
                    {
                        "id": "a1",
                        "from": "x@greenhouse-mail.io",
                        "subject": "Thanks for applying",
                        "date": "2026-11-28T15:23:00Z",
                        "snippet": "hi",
                    }
                ]
            }
        }
    )

    headers = await adapter(server).search(query='"Acme"', since=SINCE, limit=5)

    name, arguments, is_read = server.calls[0]
    assert (name, is_read) == ("search_emails", True)
    assert arguments["maxResults"] == 5
    assert arguments["query"].endswith(f"after:{int(SINCE.timestamp())}")
    assert [h.message_id for h in headers] == ["a1"]
    assert headers[0].received_at == datetime(2026, 11, 28, 15, 23, tzinfo=UTC)


def test_odd_shapes_and_dates_are_read_and_unusable_rows_skipped() -> None:
    payload = [
        {"messageId": 7, "sender": "a@b.co", "internalDate": "1796052180000", "subject": "s"},
        {"id": "r", "from": "a@b.co", "date": "Sat, 28 Nov 2026 15:23:00 +0000"},
        {"id": "naive", "from": "a@b.co", "date": "2026-11-28T15:23:00"},
        {"id": "no-sender", "date": "2026-11-28T15:23:00Z"},
        {"id": "bad-date", "from": "a@b.co", "date": "yesterday-ish"},
        "not a message",
    ]

    headers = parse_headers(payload)

    assert [h.message_id for h in headers] == ["7", "r", "naive"]
    assert all(h.received_at.tzinfo is not None for h in headers)
    assert parse_headers("plain text") == []
    assert parse_headers({"unknown": []}) == []


async def test_a_body_comes_from_a_string_or_a_body_field() -> None:
    server = Server({"read_email": "Confirmation number: Z-12345"})
    assert await adapter(server).read_body("m") == "Confirmation number: Z-12345"
    assert server.calls[0] == ("read_email", {"messageId": "m"}, True)

    server.replies["read_email"] = {"body": "hello"}
    assert await adapter(server).read_body("m") == "hello"


async def test_a_reply_with_no_body_is_refused() -> None:
    with pytest.raises(PermanentError):
        await adapter(Server({"read_email": {"other": 1}})).read_body("m")
