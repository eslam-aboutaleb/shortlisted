"""Idempotency for the endpoints that do not already have it.

Spec §45: an idempotency key means "same result", not "same refusal". Two of the
three endpoints that share this concern already promise that, and this
middleware must not become a second answer to it:

* **`POST /api/search`** is keyed by `search_runs.run_key`, written by
  `DiscoverJobsUseCase` in the same transaction as the cycle. A second search
  with the same key replays the recorded outcome and searches nothing.
* **`POST /api/applications/prepare`** is keyed by `applications.idempotency_key`
  and resolves to the *same application row* through
  `ApplicationRepository.get_by_idempotency_key`. That is a stronger answer than a
  cached body: the caller gets the same id, the same status and the same plan,
  because it *is* the same row.
* **`POST /api/applications/{id}/submit`** has neither. Its guard is that the
   request carries its own approval decision — correct, and not a substitute: a
   double-clicked button, a client retry after a dropped response, or two tabs
   pressing Submit twice all carry a *valid* decision each time, and only the
   second one has to be stopped. This is also the one endpoint where the key is
   required, not merely honoured, because a submit nothing identifies is a submit
   nothing can answer later.

So the policy is explicit rather than blanket. `ALREADY_GUARANTEED` names the two
endpoints whose guarantee lives in the domain, and this middleware passes them
straight through; `GUARDED` names the one that needs a key of its own.
`idempotency_keys` is therefore the single source of truth for exactly one
operation. Writing a row for `/search` as well would give two records that can
disagree, and the one that is wrong would be the one nobody reads.

A second request arriving while the first is still running answers `409`, not a
stored body: handing a caller an answer to a request that has not finished is
worse than refusing it.

**On `result_ref`.** The table stores a reference, not a body, so this module
writes the recorded response as a JSON document into that text column and reads it
back. A `response_body` column would be the honest home for it; that is a
migration, and migrations are not this plan's file.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, cast

from sqlalchemy import text
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.domain.common.ids import DEFAULT_CANDIDATE_ID, CandidateId
from app.interfaces.api.middleware.errors import (
    problem as error_problem,
)
from app.interfaces.api.middleware.errors import (
    trace_id_of,
)

IDEMPOTENCY_HEADER = "Idempotency-Key"
CANDIDATE_HEADER = "X-Candidate-Id"
REPLAY_HEADER = "Idempotent-Replay"

#: Bound on the key. An unbounded header is stored once per request, so an
#: unbounded key is a row of unbounded width for every request a caller sends.
MAX_KEY_LENGTH: Final[int] = 255

#: How long a recorded answer stands. The table has an `expires_at` and an index
#: on it; nothing sweeps expired rows yet, so `_claim` takes an expired row over
#: rather than relying on a delete that may not have run.
RECORD_TTL_SECONDS: Final[int] = 86_400

SEARCH_PATH: Final[str] = "/api/search"
PREPARE_PATH: Final[str] = "/api/applications/prepare"
SUBMIT_PATTERN: Final[str] = r"^/api/applications/[^/]+/submit$"

OPERATION_SEARCH: Final[str] = "search"
OPERATION_PREPARE: Final[str] = "applications.prepare"
OPERATION_SUBMIT: Final[str] = "applications.submit"

STATUS_IN_PROGRESS: Final[str] = "in_progress"
STATUS_COMPLETED: Final[str] = "completed"


@dataclass(frozen=True, slots=True)
class IdempotentEndpoint:
    """One replay-guarded endpoint.

    `pattern` matches a request path exactly, and that is deliberate:
    `/submit/extra` is not `/submit`, and neither requirement is
    documented anywhere.

    `required` marks an endpoint whose key is not optional. A submit
    is the one operation where the key is what makes a replay
    answerable at all: a replayed submit nothing identifies is a second
    application sent to an employer who already has one. So a submit
    without the key is refused with a field error naming the header,
    rather than being let through to rely on the endpoint's own
    compare-and-set alone.
    """

    operation: str
    pattern: str
    required: bool = False


#: Endpoints whose idempotency the domain already guarantees.
ALREADY_GUARANTEED: Final[tuple[IdempotentEndpoint, ...]] = (
    IdempotentEndpoint(OPERATION_SEARCH, rf"^{SEARCH_PATH}$"),
    IdempotentEndpoint(OPERATION_PREPARE, rf"^{PREPARE_PATH}$"),
)

#: Endpoints this middleware guards.
GUARDED: Final[tuple[IdempotentEndpoint, ...]] = (
    IdempotentEndpoint(OPERATION_SUBMIT, SUBMIT_PATTERN, required=True),
)


def operation_for(path: str) -> IdempotentEndpoint | None:
    """The guarded operation for a path, or `None` for "not mine to touch"."""
    for endpoint in GUARDED:
        if re.match(endpoint.pattern, path):
            return endpoint
    return None


def already_guaranteed_for(path: str) -> IdempotentEndpoint | None:
    """The domain-guaranteed operation for a path, for reporting and tests."""
    for endpoint in ALREADY_GUARANTEED:
        if re.match(endpoint.pattern, path):
            return endpoint
    return None


def request_fingerprint(operation: str, method: str, path: str, body: bytes) -> str:
    """A stable digest of what was asked for.

    Reusing one key for a *different* submission is a client bug, and answering it
    with the first answer would be a lie: the caller would believe a request it
    never made was applied. The approval decision is inside the digest and never
    leaves it.
    """
    digest = hashlib.sha256()
    for part in (operation, method.upper(), path):
        digest.update(part.encode("utf-8"))
        digest.update(b"\0")
    digest.update(body)
    return digest.hexdigest()


def problem(
    *,
    status_code: int,
    title: str,
    detail: str,
    code: str,
    trace_id: str | None = None,
    errors: list[dict[str, str]] | None = None,
) -> JSONResponse:
    """The app's own problem body, from `middleware.errors.problem`.

    Imported rather than re-derived: a second problem shape would be a second
    vocabulary for one API, and a client that reads `code` from a
    `409 idempotency_key_in_progress` would find it missing here.

    `errors` is the per-field list the client already parses, so a header
    the submit call needs is named the way a field it needs would be.
    """
    return JSONResponse(
        status_code=status_code,
        content=error_problem(
            status_code=status_code,
            title=title,
            detail=detail,
            code=code,
            trace_id=trace_id,
            extra={"errors": errors} if errors else None,
        ),
        media_type="application/problem+json",
    )


def _missing_key_problem(request: Request) -> JSONResponse:
    """The refusal for a guarded request that carries no key.

    Nothing identifies this submit, so nothing can answer a replay of
    it: the header is named as a field, which is what a client already
    knows how to read off a 422, rather than as prose it would have to
    parse.
    """
    return problem(
        status_code=422,
        title="Missing idempotency key",
        detail=(
            f"The {IDEMPOTENCY_HEADER} header is required on a submission: "
            "without it nothing can tell a replayed submit from a second one."
        ),
        code="idempotency_key_required",
        trace_id=trace_id_of(request),
        errors=[
            {
                "field": IDEMPOTENCY_HEADER,
                "message": (
                    "Send a key that identifies this submission, one the "
                    "client keeps for as long as the submission is in flight."
                ),
                "type": "missing",
            }
        ],
    )


class IdempotencyMiddleware(BaseHTTPMiddleware):
    """Replays a guarded request's recorded answer instead of running it twice.

    `uow_factory` is injected rather than imported so a test can run this over a
    database it controls, and so the middleware never reaches for a global engine.
    """

    def __init__(self, app: Any, *, uow_factory: Callable[[], Any]) -> None:
        super().__init__(app)
        self._uow_factory = uow_factory

    async def dispatch(  # noqa: PLR0911 - one early answer per guard, not per branch
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method.upper() != "POST":
            return await call_next(request)
        endpoint = operation_for(request.url.path)
        if endpoint is None:
            # Either this endpoint needs nothing, or it already guarantees the
            # property in the domain. Both mean: touch nothing.
            return await call_next(request)
        raw_key = request.headers.get(IDEMPOTENCY_HEADER)
        if raw_key is None or not raw_key.strip():
            if endpoint.required:
                return _missing_key_problem(request)
            return await call_next(request)
        key = raw_key.strip()
        if len(key) > MAX_KEY_LENGTH:
            return problem(
                status_code=400,
                title="Invalid idempotency key",
                detail=(
                    f"The {IDEMPOTENCY_HEADER} header must be at most {MAX_KEY_LENGTH} characters."
                ),
                code="idempotency_key_too_long",
            )
        body = await request.body()
        fingerprint = request_fingerprint(
            endpoint.operation, request.method, request.url.path, body
        )
        owner = owner_of(request)
        replay = await self._replay(
            key=key, owner=owner, operation=endpoint.operation, fingerprint=fingerprint
        )
        if replay is not None:
            return replay
        try:
            response = await call_next(request)
            materialised, payload = await drain(response)
        except Exception:
            # A crash between the claim and the answer would otherwise answer 409
            # for ever, because nothing would ever release the key.
            await self._release(key=key, owner=owner)
            raise
        if 200 <= materialised.status_code < 300:
            await self._record(
                key=key,
                owner=owner,
                operation=endpoint.operation,
                status_code=materialised.status_code,
                payload=payload,
                request_hash=fingerprint,
            )
        else:
            # A refusal is not a result. Recording it would turn a transient
            # refusal into a permanent one for that key.
            await self._release(key=key, owner=owner)
        return materialised

    async def _replay(
        self, *, key: str, owner: CandidateId, operation: str, fingerprint: str
    ) -> Response | None:
        """The recorded answer, or `None` when this caller owns the key.

        A row with no `result_ref` is a claim nobody finished: the request is in
        flight, or the process holding it died. Either way the honest answer is
        `409`, and after `expires_at` the key is free again.
        """
        async with self._uow_factory() as uow:
            row = (
                (
                    await uow.session.execute(
                        text(
                            """
                        SELECT operation, result_ref, expires_at
                          FROM idempotency_keys
                         WHERE candidate_id = :candidate_id AND key = :key
                        """
                        ),
                        {"candidate_id": str(owner), "key": key},
                    )
                )
                .mappings()
                .first()
            )
            await uow.commit()
        if row is None:
            await self._claim(key=key, owner=owner, operation=operation)
            return None
        if row["expires_at"] is not None and _expired(row["expires_at"]):
            await self._claim(key=key, owner=owner, operation=operation)
            return None
        if str(row["operation"]) != operation:
            return problem(
                status_code=422,
                title="Idempotency key already used",
                detail="This key was recorded against a different operation.",
                code="idempotency_key_ambiguous",
            )
        recorded = row["result_ref"]
        if recorded is None:
            return problem(
                status_code=409,
                title="Request in progress",
                detail="A request with this idempotency key is still running.",
                code="idempotency_key_in_progress",
            )
        recorded_hash, payload = _split_recorded(recorded)
        if recorded_hash is not None and recorded_hash != fingerprint:
            return problem(
                status_code=422,
                title="Idempotency key reused for a different request",
                detail="The same key was already used with a different body or path.",
                code="idempotency_key_reuse",
            )
        return JSONResponse(
            status_code=int(payload.get("status_code", 200)),
            content=payload.get("body", {}),
            headers={REPLAY_HEADER: "true"},
        )

    async def _claim(self, *, key: str, owner: CandidateId, operation: str) -> None:
        """Take the key, or take over an expired one."""
        async with self._uow_factory() as uow:
            await uow.session.execute(
                text(
                    """
                    INSERT INTO idempotency_keys
                        (id, candidate_id, key, operation, result_ref, expires_at)
                    VALUES
                        (gen_random_uuid(), :candidate_id, :key, :operation, NULL,
                         now() + make_interval(secs => :ttl))
                    ON CONFLICT (candidate_id, key) DO UPDATE
                        SET operation = EXCLUDED.operation,
                            result_ref = NULL,
                            expires_at = EXCLUDED.expires_at
                      WHERE idempotency_keys.expires_at IS NOT NULL
                        AND idempotency_keys.expires_at <= now()
                    """
                ),
                {
                    "candidate_id": str(owner),
                    "key": key,
                    "operation": operation,
                    "ttl": RECORD_TTL_SECONDS,
                },
            )
            await uow.commit()

    async def _release(self, *, key: str, owner: CandidateId) -> None:
        """Give a key back, so a legitimate retry is still possible."""
        async with self._uow_factory() as uow:
            await uow.session.execute(
                text(
                    """
                    DELETE FROM idempotency_keys
                     WHERE candidate_id = :candidate_id AND key = :key
                    """
                ),
                {"candidate_id": str(owner), "key": key},
            )
            await uow.commit()

    async def _record(
        self,
        *,
        key: str,
        owner: CandidateId,
        operation: str,
        status_code: int,
        payload: bytes,
        request_hash: str,
    ) -> None:
        """Store what the guarded request answered."""
        document = json.dumps(
            {
                "status_code": status_code,
                "body": json.loads(payload.decode("utf-8", errors="replace") or "null"),
                "request_hash": request_hash,
            },
            separators=(",", ":"),
        )
        async with self._uow_factory() as uow:
            await uow.session.execute(
                text(
                    """
                    UPDATE idempotency_keys
                       SET operation = :operation, result_ref = :result_ref
                     WHERE candidate_id = :candidate_id AND key = :key
                    """
                ),
                {
                    "candidate_id": str(owner),
                    "key": key,
                    "operation": operation,
                    "result_ref": document,
                },
            )
            await uow.commit()


async def drain(response: Response) -> tuple[Response, bytes]:
    """A response and its body, read once.

    `BaseHTTPMiddleware` hands back a streaming response, which has no `.body()`;
    recording what the endpoint answered means consuming the stream and handing
    the same bytes on unchanged. Rewinding it here is what lets the original
    response reach the caller untouched.
    """
    stream = getattr(response, "body_iterator", None)
    if stream is None:
        return response, b""
    chunks = [chunk async for chunk in stream]
    payload = b"".join(
        bytes(chunk) if isinstance(chunk, bytes | memoryview) else bytes(str(chunk), "utf-8")
        for chunk in chunks
    )
    headers = dict(response.headers)
    rebuilt = Response(
        content=payload,
        status_code=response.status_code,
        headers=headers,
        media_type=response.media_type,
    )
    if response.background is not None:
        rebuilt.background = response.background
    return rebuilt, payload


def owner_of(request: Request) -> CandidateId:
    """The candidate this request is for.

    The header exists so a multi-candidate deployment does not have to fork the
    middleware; the default is the local single user every other part of the API
    already assumes.
    """
    header = request.headers.get(CANDIDATE_HEADER)
    if header:
        return CandidateId(header.strip())
    return DEFAULT_CANDIDATE_ID


def _split_recorded(recorded: str) -> tuple[str | None, dict[str, Any]]:
    """A `result_ref` document, and the request digest it was recorded with.

    A row written before the fingerprint was part of the document has no digest;
    it is replayed as-is rather than rejected, because a key that already has an
    answer has to keep giving it.
    """
    try:
        document = json.loads(recorded)
    except (TypeError, ValueError):
        return None, {}
    if not isinstance(document, dict):
        return None, {}
    return document.get("request_hash"), document


def _expired(expires_at: Any) -> bool:
    """Whether an `expires_at` has passed. A naive value is read as UTC."""
    value = cast("datetime", expires_at)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value <= datetime.now(UTC)


__all__ = [
    "ALREADY_GUARANTEED",
    "CANDIDATE_HEADER",
    "GUARDED",
    "IDEMPOTENCY_HEADER",
    "MAX_KEY_LENGTH",
    "RECORD_TTL_SECONDS",
    "REPLAY_HEADER",
    "IdempotencyMiddleware",
    "IdempotentEndpoint",
    "already_guaranteed_for",
    "drain",
    "operation_for",
    "owner_of",
    "request_fingerprint",
]
