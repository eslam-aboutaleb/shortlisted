"""Smoke the explicit synthetic stack over HTTP, including its real queue worker.

Run after `docker compose -f docker-compose.acceptance.yml up -d --build`.
Only the acceptance stack is supported; no external employer or model is used.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from http.client import HTTPException, HTTPResponse
from typing import Any
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

API = os.environ.get("ACCEPTANCE_API_ORIGIN", "http://127.0.0.1:18010") + "/api"
FRONTEND = os.environ.get("ACCEPTANCE_FRONTEND_ORIGIN", "http://127.0.0.1:15173")


def open_fixture_url(
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 60,
) -> HTTPResponse:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Only a loopback HTTP acceptance stack is supported")
    request = Request(url, data=data, headers=headers or {})  # noqa: S310 - loopback HTTP only
    return urlopen(request, timeout=timeout)  # noqa: S310 - validated loopback HTTP above


def wait_for_fixture_url(url: str) -> bytes:
    """Wait for read-only startup probes; never replay a mutating smoke request."""
    deadline = time.monotonic() + 180
    while True:
        try:
            with open_fixture_url(url, timeout=min(5, deadline - time.monotonic())) as response:
                return response.read()
        except (URLError, HTTPException, ConnectionError, TimeoutError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)


def request(path: str, body: dict[str, Any] | None = None) -> Any:
    headers = {"Content-Type": "application/json", "Idempotency-Key": str(uuid.uuid4())}
    payload = json.dumps(body).encode() if body is not None else None
    with open_fixture_url(API + path, data=payload, headers=headers) as response:
        return json.load(response)


def main() -> None:
    wait_for_fixture_url(API + "/health")
    assert request("/acceptance/identity") == {"fixture": True, "provider": "scripted"}
    assert b'id="root"' in wait_for_fixture_url(FRONTEND + "/workspace"), (
        "Frontend did not serve the workspace shell"
    )
    thread = request("/assistant/threads", {"title": "Synthetic stack smoke"})
    reply = request(
        f"/assistant/threads/{thread['id']}/messages",
        {
            "content": "Find Python roles and prepare one for review",
        },
    )
    receipts = {call["tool_name"]: call["output_result"] for call in reply["tool_calls"]}
    search = receipts["search_jobs"]
    assert search["matches_found"] == 1, search
    assert search["jobs"][0]["company"] == "Acceptance Fixture Employer", search
    assert receipts["prepare_application"]["submitted"] is False
    batch = request(
        "/automation/batches",
        {
            "job_ids": [search["jobs"][0]["id"]],
            "idempotency_key": "stack-smoke:" + uuid.uuid4().hex,
            "mode": "PREPARE_ONLY",
        },
    )
    deadline = time.monotonic() + 120
    while True:
        batch = request(f"/automation/batches/{batch['id']}")
        if batch["status"] == "NEEDS_ATTENTION":
            break
        assert batch["status"] in {"QUEUED", "RUNNING"}, batch
        assert time.monotonic() < deadline, "The fixture worker did not finish the queued plan"
        time.sleep(0.5)
    items = request(f"/automation/batches/{batch['id']}/items")["items"]
    assert len(items) == 1 and items[0]["application_id"], items
    application = request(f"/applications/{items[0]['application_id']}")
    assert application["mode"] == "PREPARE_ONLY", application
    assert batch["succeeded"] == 0 and batch["uncertain"] == 0, batch
    print(
        "Synthetic stack smoke passed: HTTP search/preparation and real queued preparation; "
        "no submissions."
    )


if __name__ == "__main__":
    main()
