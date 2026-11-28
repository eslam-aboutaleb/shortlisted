"""A `MailSearch` over any Gmail-style MCP server the operator allowlists.

Tool names and argument names are operator configuration, because Gmail MCP
servers differ. The reply is read leniently: a list, or a dict holding the
list under a common key, with each message's id, sender, subject, date and
snippet found under their usual names. The adapter only ever calls the two
read tools it is configured with, so it cannot send, label or delete mail.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from app.application.confirmation.mail_check import MailHeader
from app.domain.common.errors import PermanentError
from app.infrastructure.mcp.client import McpClient

_LIST_KEYS = ("messages", "emails", "results", "threads", "items", "data")
_ID_KEYS = ("id", "messageId", "message_id")
_FROM_KEYS = ("from", "sender", "from_address", "fromAddress")
_DATE_KEYS = ("date", "received_at", "receivedAt", "internalDate", "sent_at", "sentAt")
_BODY_KEYS = ("body", "text", "plain", "content", "snippet")


def _first(item: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if item.get(key) not in (None, ""):
            return item[key]
    return None


def _parse_date(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, int | float) or (isinstance(raw, str) and raw.isdigit()):
        seconds = float(raw)
        return datetime.fromtimestamp(seconds / 1000 if seconds > 1e11 else seconds, UTC)
    text = str(raw)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _messages(payload: Any) -> list[Mapping[str, Any]]:
    if isinstance(payload, Mapping):
        for key in _LIST_KEYS:
            if isinstance(payload.get(key), list):
                payload = payload[key]
                break
    if not isinstance(payload, list):
        return []
    return [item for item in payload if isinstance(item, Mapping)]


def parse_headers(payload: Any) -> list[MailHeader]:
    """Headers from a search reply; a message missing id, sender or date is skipped."""
    headers: list[MailHeader] = []
    for item in _messages(payload):
        message_id = _first(item, _ID_KEYS)
        sender = _first(item, _FROM_KEYS)
        received = _parse_date(_first(item, _DATE_KEYS))
        if message_id is None or sender is None or received is None:
            continue
        headers.append(
            MailHeader(
                message_id=str(message_id),
                sender=str(sender),
                subject=str(item.get("subject") or ""),
                received_at=received,
                snippet=str(item.get("snippet") or ""),
            )
        )
    return headers


class McpMailSearch:
    """Read-only mailbox search through the operator's Gmail-style MCP server."""

    def __init__(
        self,
        client: McpClient,
        *,
        search_tool: str,
        read_tool: str,
        query_arg: str = "query",
        limit_arg: str = "maxResults",
        id_arg: str = "messageId",
    ) -> None:
        self._client = client
        self._search_tool = search_tool
        self._read_tool = read_tool
        self._query_arg = query_arg
        self._limit_arg = limit_arg
        self._id_arg = id_arg

    async def search(self, *, query: str, since: datetime, limit: int) -> list[MailHeader]:
        # Gmail's own search syntax carries the lower time bound.
        bounded = f"{query} after:{int(since.timestamp())}"
        payload = await self._client.call_tool(
            self._search_tool,
            {self._query_arg: bounded, self._limit_arg: limit},
            is_read=True,
        )
        return parse_headers(payload)

    async def read_body(self, message_id: str) -> str:
        payload = await self._client.call_tool(
            self._read_tool, {self._id_arg: message_id}, is_read=True
        )
        if isinstance(payload, str):
            return payload
        if isinstance(payload, Mapping):
            body = _first(payload, _BODY_KEYS)
            if body is not None:
                return str(body)
        raise PermanentError("The mail server returned no readable body")
