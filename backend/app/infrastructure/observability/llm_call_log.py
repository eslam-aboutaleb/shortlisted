"""The `llm_call_log` recorder (spec §59, engineering spec §23).

The gateway already has a `recorder` hook - it calls
`self._recorder.record(...)` after every attempt, successful or not - and this
is the implementation of that hook. Nothing in `llm/gateway.py` changes.

**What is recorded.** Purpose, model, prompt version, token counts, cost,
latency, whether the schema validated, the taxonomy error code, and the ids that
make a row attributable: workflow, application, job, and the trace id when one
exists. That is enough to answer "what did this feature cost this month" and
"how often does validation fail".

**What is never recorded.** No prompt, no completion, no CV, no answer. The
hook is not even *given* the prompt or the completion: the gateway passes usage
and provenance only, so there is nothing here to redact. `prompt_hash` is a
hash of the prompt's identity - purpose, version, model - not of its text,
because the text is not available here and a hash of it would be a hash of
candidate data.

**Cost is a decimal string.** A binary float cannot hold a currency amount, and
`llm_call_log.cost_usd` is `Numeric(12,6)` for the same reason the jobs API
keeps salaries as strings.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from app.domain.common.errors import DomainError
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, CandidateId
from app.domain.ports import LLMUsage
from app.infrastructure.db.models import LLMCallLog as LLMCallLogModel

logger = logging.getLogger(__name__)

#: Separates the parts of the identity hash, so `("ab", "c")` and `("a", "bc")`
#: cannot collide.
_HASH_SEPARATOR: Final[str] = "\x1f"

#: `LLMCallLog.cost_usd` is `Numeric(12,6)`.
COST_SCALE: Final[int] = 6


@dataclass(frozen=True, slots=True)
class RecordedCall:
    """One recorded call, as the row holds it.

    Returned so a caller - and a test - can see exactly what was persisted
    without reading the table back.
    """

    purpose: str
    model: str
    prompt_version: str
    prompt_hash: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal | None
    latency_ms: int
    is_schema_valid: bool
    error: str | None
    finish_reason: str | None = None


class SqlLLMCallRecorder:
    """Writes one `llm_call_log` row per call, over the caller's session.

    The candidate is bound at construction rather than per call: the gateway
    passes no `candidate_id`, and a recorder that inferred one would either
    guess or drop the row. `DEFAULT_CANDIDATE_ID` is the v1 single local
    candidate, which is a fact about the deployment rather than an invention.
    """

    def __init__(
        self,
        session: Any,
        *,
        candidate_id: CandidateId | str = DEFAULT_CANDIDATE_ID,
    ) -> None:
        self._session = session
        self._candidate_id = str(candidate_id)

    async def record(  # noqa: PLR0917 - the gateway's hook signature, fixed by contract
        self,
        purpose: str,
        model: str,
        prompt_version: str,
        usage: LLMUsage | None = None,
        latency_ms: int | None = None,
        schema_valid: bool | None = None,
        error: BaseException | str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> RecordedCall:
        """Record one call. Never raises: a lost metric must not fail a request."""
        try:
            return await self._write(
                purpose=purpose,
                model=model,
                prompt_version=prompt_version,
                usage=usage,
                latency_ms=latency_ms,
                schema_valid=schema_valid,
                error=error,
                metadata=metadata or {},
            )
        except Exception:  # a lost metric must not fail the call it observes
            logger.warning(
                "an LLM call could not be recorded",
                extra={"purpose": purpose, "model": model, "prompt_version": prompt_version},
            )
            return RecordedCall(
                purpose=purpose,
                model=model,
                prompt_version=prompt_version,
                prompt_hash="",
                prompt_tokens=0,
                completion_tokens=0,
                cost_usd=Decimal("0"),
                latency_ms=0,
                is_schema_valid=False,
                error=None,
            )

    async def _write(
        self,
        *,
        purpose: str,
        model: str,
        prompt_version: str,
        usage: LLMUsage | None,
        latency_ms: int | None,
        schema_valid: bool | None,
        error: BaseException | str | None,
        metadata: dict[str, str],
    ) -> RecordedCall:
        tokens = usage or LLMUsage()
        cost = (
            tokens.cost_usd
            if tokens.cost_usd is None or isinstance(tokens.cost_usd, Decimal)
            else Decimal(str(tokens.cost_usd))
        )
        recorded = RecordedCall(
            purpose=purpose,
            model=model,
            prompt_version=prompt_version,
            prompt_hash=prompt_identity(
                purpose=purpose, prompt_version=prompt_version, model=model
            ),
            prompt_tokens=tokens.prompt_tokens,
            completion_tokens=tokens.completion_tokens,
            cost_usd=cost,
            latency_ms=int(latency_ms or 0),
            is_schema_valid=bool(schema_valid),
            error=error_code_of(error),
        )
        row = LLMCallLogModel(
            candidate_id=metadata.get("candidate_id", self._candidate_id),
            purpose=purpose,
            model=model,
            prompt_version=prompt_version,
            prompt_hash=recorded.prompt_hash,
            application_id=_uuid_or_none(metadata.get("application_id")),
            job_id=_uuid_or_none(metadata.get("job_id")),
            prompt_tokens=recorded.prompt_tokens,
            completion_tokens=recorded.completion_tokens,
            cost_usd=cost,
            latency_ms=recorded.latency_ms,
            is_schema_valid=recorded.is_schema_valid,
            error=recorded.error,
            trace_id=metadata.get("trace_id"),
            finish_reason=_finish_reason_of(metadata.get("finish_reason")),
        )
        self._session.add(row)
        await self._session.flush()
        return recorded


def prompt_identity(*, purpose: str, prompt_version: str, model: str) -> str:
    """A stable hash of *which* prompt was used.

    Not a hash of the prompt's text. The recorder is never given the text -
    that is the point - so a text hash would be a hash of nothing, and one
    computed elsewhere would be a hash of the CV.
    """
    joined = _HASH_SEPARATOR.join((purpose, prompt_version, model))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _finish_reason_of(value: str | None) -> str | None:
    """`llm_call_log.finish_reason`, read from the call's metadata.

    The gateway's hook does not pass one, so this is `None` for every call the
    gateway records. The column exists and is populated when a caller knows it;
    nothing here invents a value.
    """
    return value or None


def error_code_of(error: BaseException | str | None) -> str | None:
    """A taxonomy code, or `None`.

    Never the message: a message can quote a posting, a prompt or a provider
    response, and this column is read by the cost report.
    """
    if error is None:
        return None
    if isinstance(error, DomainError):
        return error.code
    return type(error).__name__


def _uuid_or_none(value: str | None) -> Any:
    """A `uuid.UUID` for a metadata id, or `None`.

    A malformed id is dropped rather than raising: a broken `metadata` entry
    must not cost the whole call its cost row.
    """
    import uuid

    if not value:
        return None
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        logger.warning("an id in the LLM metadata was not a uuid and was dropped")
        return None


__all__ = [
    "COST_SCALE",
    "RecordedCall",
    "SqlLLMCallRecorder",
    "error_code_of",
    "prompt_identity",
]
