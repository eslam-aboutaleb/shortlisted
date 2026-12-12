"""Every port the application depends on, in one place.

This module contains Protocols only: no implementations, no framework imports.
The `domain` layer may import this module, and `infrastructure` implements it,
but nothing here may know that the implementations exist. That inversion is
what lets the orchestrator depend on a source or ATS adapter without naming one.

Implementations register through a `Registry` at startup, so adding a source or
an ATS must not require editing the orchestrator.
"""

from __future__ import annotations

import typing
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from types import TracebackType
from typing import Any, Final, Literal, Protocol, Self, runtime_checkable

from app.domain.assistant.thread import AssistantThread, ThreadMessage
from app.domain.automation.batch import (
    BatchItemStatus,
    BatchRunItemRecord,
    BatchRunRecord,
    BatchRunStatus,
)
from app.domain.automation.policy import AutoApplyMode, PolicyRecord
from app.domain.common.clock import Clock, IdGenerator, RandomSource
from app.domain.common.ids import (
    ApplicationId,
    BatchRunId,
    CandidateId,
    JobId,
    ResumeId,
    RunId,
    SessionId,
    WorkflowId,
)
from app.domain.common.money import Money, MoneyLike
from app.domain.common.pagination import Cursor, Page
from app.domain.common.text_norm import JobStatus, Seniority
from app.domain.connections.capability import ConnectionCapability, ProviderPreference, ServiceType
from app.domain.job_search.campaign import SearchCampaign
from app.domain.job_search.preferences import RemoteScope

# ---------------------------------------------------------------------------
# LLM
# ---------------------------------------------------------------------------


class LLMPurpose(StrEnum):
    """Model role. Each role maps to a separately configured model."""

    EXTRACTION = "extraction"
    CLASSIFICATION = "classification"
    EMBEDDINGS = "embeddings"
    JOB_MATCHING = "job_matching"
    ANSWER_GENERATION = "answer_generation"
    VALIDATION = "validation"
    TAILORING = "tailoring"
    REVIEWER = "reviewer"


@dataclass(frozen=True, slots=True)
class LLMMessage:
    """One chat message.

    `content` may contain `<untrusted_content>` sections. The gateway never
    promotes untrusted text into a system message, and the redaction filter
    runs over every message before it leaves the process.
    """

    role: Literal["system", "user", "assistant"]
    content: str
    name: str | None = None


@dataclass(frozen=True, slots=True)
class LLMRequest:
    """A single, budgeted call to the gateway."""

    purpose: str
    messages: list[LLMMessage]
    prompt_version: str
    response_schema: dict[str, Any] | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: Decimal | None = Decimal("0")

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """A parsed, schema-validated response plus its provenance.

    `raw_text` is retained for audit and for the validator stage; it is never
    trusted as an answer on its own.
    """

    text: str
    parsed: dict[str, Any] | None
    model: str
    usage: LLMUsage
    finish_reason: str
    prompt_version: str

    @property
    def was_schema_valid(self) -> bool:
        return self.parsed is not None


@runtime_checkable
class LLMProvider(Protocol):
    """The single gateway to every model."""

    async def complete(self, request: LLMRequest) -> LLMResponse:
        """Return a schema-valid response or raise a classified error."""
        ...

    async def complete_structured(self, request: LLMRequest, schema: dict[str, Any]) -> LLMResponse:
        """Complete and parse against `schema`.

        A schema violation is a `PermanentError` for that attempt. It must not
        silently fall through to another provider.
        """
        ...

    async def embed(self, texts: list[str], *, purpose: str = "embeddings") -> list[list[float]]:
        """Return one embedding per input text, in order."""
        ...

    async def is_reachable(self) -> bool:
        """Cheap liveness probe used by `/api/health`."""
        ...


# ---------------------------------------------------------------------------
# Embeddings
# ---------------------------------------------------------------------------


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Vector embeddings for hybrid retrieval."""

    model: str
    dimensions: int

    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


@runtime_checkable
class Retriever(Protocol):
    """Hybrid retrieval: structured filters, keyword match and vector match."""

    async def search(
        self,
        query: str,
        *,
        candidate_id: CandidateId,
        limit: int = 20,
        filters: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]: ...


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    """One retrieved passage with the provenance the answer engine needs.

    `source_id` is what a generated claim is verified against, so it must be
    stable and must never be synthesised by the model.
    """

    content: str
    source_type: Literal["career_fact", "resume", "job", "answer_bank", "document"]
    source_id: str
    score: float
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Job sources
# ---------------------------------------------------------------------------


class ComplianceVerdict(StrEnum):
    """Per-domain robots/ToS decision, surfaced to the user rather than hidden."""

    ALLOWED = "ALLOWED"
    DISALLOWED = "DISALLOWED"
    UNKNOWN = "UNKNOWN"
    USER_OVERRIDE = "USER_OVERRIDE"


@dataclass(frozen=True, slots=True)
class ComplianceDecision:
    """Outcome of a `CompliancePolicy` check for one host."""

    host: str
    verdict: ComplianceVerdict
    reason: str
    robots_fetched_at: datetime | None = None
    override_id: str | None = None


@runtime_checkable
class CompliancePolicy(Protocol):
    """Decide whether a host may be fetched, and record the reason."""

    async def check(self, host: str, *, purpose: str) -> ComplianceDecision: ...

    async def record_override(self, host: str, *, reason: str, actor: str) -> str:
        """Persist a user-owned override and return its audit id."""
        ...


@dataclass(frozen=True, slots=True)
class RawJob:
    """A posting exactly as a source returned it, before normalisation."""

    source: str
    external_id: str
    url: str
    title: str
    description_html: str
    company_raw: str
    location_raw: str | None = None
    remote: bool | None = None
    salary_raw: str | None = None
    currency_raw: str | None = None
    posted_at: datetime | None = None
    employment_type: str | None = None
    seniority_raw: str | None = None
    tags: tuple[str, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class JobQuery:
    """A single source request, already expanded from the search matrix."""

    keywords: tuple[str, ...]
    location: str | None = None
    remote_only: bool = False
    page: int = 1
    limit: int = 50
    since: datetime | None = None
    roles: tuple[str, ...] = ()
    locations: tuple[str, ...] = ()
    #: The candidate's remote reach, `UNKNOWN` until they choose one: a query
    #: built without it asks about every arrangement, never remote-only.
    remote_scope: RemoteScope = RemoteScope.UNKNOWN


@runtime_checkable
class JobSource(Protocol):
    """A place jobs come from.

    Implementations must be pure adapters: fetch, map, and return. Filtering,
    scoring and dedup happen in the application layer, so a source can never
    decide what the candidate sees.
    """

    name: str

    @property
    def requires_credentials(self) -> bool: ...

    async def is_configured(self) -> bool:
        """False when required keys are absent; the source is then skipped."""
        ...

    async def search(self, query: JobQuery) -> list[RawJob]:
        """Every posting matching the query. Raises `BlockedError` on a
        compliance refusal."""
        ...

    async def get_job(self, job_url: str) -> RawJob:
        """One posting by its canonical URL, description included."""
        ...

    async def supports_application(self) -> bool:
        """True when applications through this source are supported."""
        ...

    async def close(self) -> None: ...


@runtime_checkable
class LivenessProbe(Protocol):
    """Zero-token check that a posting is still open.

    A probe answers one question — is this URL still a live posting? —
    before the pipeline spends evaluation budget on it. It is
    deliberately conservative: only a definitive dead signal (an
    HTTP 404/410, or the wrapped source's "no such posting" error)
    may report `False`. Every uncertain outcome reports `True`,
    because losing a real posting to a probe error is worse than
    spending evaluation budget on a dead one.
    """

    name: str

    async def is_live(self, job_url: str) -> bool:
        """True when the posting is open, or its state is uncertain."""
        ...

    async def is_live_batch(self, job_urls: list[str]) -> dict[str, bool]:
        """Liveness for every URL, keyed by the URL itself."""
        ...


@runtime_checkable
class WebSearchProvider(Protocol):
    """Optional discovery adapter. Default-off; `NullWebSearch` when unset."""

    name: str

    async def search(self, query: str, *, limit: int = 10) -> list[RawJob]: ...


@runtime_checkable
class AlertInbox(Protocol):
    """Reads job-alert emails from a user-authorised mailbox."""

    async def fetch_unseen(self, *, since: datetime | None = None) -> list[RawJob]: ...


# ---------------------------------------------------------------------------
# ATS adapters
# ---------------------------------------------------------------------------


class FieldKind(StrEnum):
    TEXT = "TEXT"
    EMAIL = "EMAIL"
    PHONE = "PHONE"
    TEXTAREA = "TEXTAREA"
    SELECT = "SELECT"
    MULTISELECT = "MULTISELECT"
    CHECKBOX = "CHECKBOX"
    RADIO = "RADIO"
    FILE = "FILE"
    DATE = "DATE"
    URL = "URL"
    UNKNOWN = "UNKNOWN"


class ValidationRuleKind(StrEnum):
    """The constraint kinds an HTML control declares (spec §25)."""

    MIN_LENGTH = "min_length"
    MAX_LENGTH = "max_length"
    MIN = "min"
    MAX = "max"
    PATTERN = "pattern"


@dataclass(frozen=True, slots=True)
class ValidationRule:
    """One declarative constraint a control carries (spec §25).

    `value` is the raw attribute value exactly as the page declared it;
    interpreting it - a length, a bound, a regex - is the answerer's
    job, not the extractor's.
    """

    kind: ValidationRuleKind
    value: str
    message: str | None = None


#: Confidence below this routes a field to the user (spec §25). Guessing a
#: low-confidence field is a correctness bug: the wrong answer reaches an
#: employer.
UNKNOWN_THRESHOLD: Final = 0.5


@dataclass(frozen=True, slots=True)
class ApplicationField:
    """One extracted form control (spec §25).

    Every attribute the spec requires is carried: name, label,
    placeholder, aria-label, input type, the options of each control
    kind, required status, validation rules, current value, section and
    step number. `confidence` below `UNKNOWN_THRESHOLD` is what routes a
    field to `NEEDS_USER_INPUT`.
    """

    field_id: str
    label: str
    kind: FieldKind
    required: bool
    options: tuple[str, ...] = ()
    current_value: str | None = None
    confidence: float = 1.0
    page_step: int = 0
    selector: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    name: str | None = None
    placeholder: str | None = None
    aria_label: str | None = None
    input_type: str | None = None
    select_options: tuple[str, ...] = ()
    radio_options: tuple[str, ...] = ()
    checkbox_options: tuple[str, ...] = ()
    validation_rules: tuple[ValidationRule, ...] = ()
    section: str | None = None

    @property
    def is_resolved(self) -> bool:
        return self.kind is not FieldKind.UNKNOWN

    @property
    def needs_user_review(self) -> bool:
        """True when the field must be escalated, never guessed."""
        return not self.is_resolved or self.confidence < UNKNOWN_THRESHOLD


@dataclass(frozen=True, slots=True)
class ApplicationForm:
    """The extracted form for one application step.

    `application_id` is None until the engine binds the form to a run
    (`dataclasses.replace`): adapters are stateless vendor knowledge and
    must not hold per-run state.
    """

    application_id: ApplicationId | None = None
    step_index: int = 0
    fields: tuple[ApplicationField, ...] = ()
    submit_label: str | None = None
    next_label: str | None = None
    has_file_input: bool = False
    is_final_step: bool = False

    def unresolved(self) -> tuple[ApplicationField, ...]:
        return tuple(f for f in self.fields if not f.is_resolved)


class InterruptReason(StrEnum):
    """Why a run paused for the user."""

    OTP_REQUIRED = "OTP_REQUIRED"
    MFA_REQUIRED = "MFA_REQUIRED"
    CAPTCHA = "CAPTCHA"
    UNKNOWN_QUESTION = "UNKNOWN_QUESTION"
    CONSENT_REQUIRED = "CONSENT_REQUIRED"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    RATE_LIMITED = "RATE_LIMITED"
    EMAIL_VERIFICATION_REQUIRED = "EMAIL_VERIFICATION_REQUIRED"
    PAYMENT_REQUIRED = "PAYMENT_REQUIRED"
    ID_UPLOAD_REQUIRED = "ID_UPLOAD_REQUIRED"


class Complexity(StrEnum):
    """Assessment effort. Video/coding/assessment flows are detected, scored,
    and skipped per user preference - never attempted automatically."""

    STANDARD = "STANDARD"
    CODING_CHALLENGE = "CODING_CHALLENGE"
    ASSESSMENT = "ASSESSMENT"
    VIDEO_INTERVIEW = "VIDEO_INTERVIEW"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class ApplicationStep:
    """A page of the application flow."""

    index: int
    url: str
    fields: tuple[ApplicationField, ...]
    is_final: bool = False


@runtime_checkable
class ATSAdapter(Protocol):
    """Vendor-specific form knowledge (spec §24).

    `capabilities` is declared, not probed: the orchestrator uses it to
    decide flow shape before navigating, and a capability that silently
    does not work is worse than one that is reported missing.

    An adapter never decides *whether* to apply - it only executes a
    prevalidated plan (spec §1). `can_handle` supersedes the retired
    `matches`; `fill_field`, `navigate_next` and `detect_submission`
    supersede the retired `submit_step`: filling is per-field so the
    engine can validate each answer before it reaches the page, and
    submission is detected from the confirmation page rather than
    assumed from a click.
    """

    name: str
    host_patterns: tuple[str, ...]
    capabilities: frozenset[str]

    def can_handle(self, url: str) -> bool:
        """True when this adapter handles the given URL."""
        ...

    async def detect_application(self, page: Any) -> bool:
        """True when the page is an application form, not a job posting."""
        ...

    async def detect_auth_requirement(self, page: Any) -> InterruptReason | None:
        """Return the interrupt this page forces, or None to proceed."""
        ...

    async def detect_captcha(self, page: Any) -> bool: ...

    async def extract_form(self, page: Any, *, step_index: int) -> ApplicationForm:
        """Map the DOM to typed fields. Low confidence yields `UNKNOWN`."""
        ...

    async def fill_field(self, page: Any, field: ApplicationField, answer: str) -> None:
        """Fill one field with a prevalidated answer.

        FILE fields are never filled here: the engine attaches a stored
        resume through `BrowserSession.upload_resume`, because the
        caller never supplies a filesystem path.
        """
        ...

    async def fill_unresolved(self, page: Any, field: ApplicationField, answer: str) -> None:
        """Fill a control the extractor could not classify.

        Only for a field the candidate answered by name: the value is
        theirs, so typing it into the control the walk resolved for
        that field carries out their instruction rather than guessing
        one. A control that turns out not to hold text fails here
        loudly, never silently.
        """
        ...

    async def navigate_next(self, page: Any) -> bool:
        """Advance to the next step. False when the flow has no next step."""
        ...

    async def submit(self, page: Any) -> bool:
        """Click the form's submit control. False when there is none.

        The click is the vendor's own control, so the vendor layer
        decides which one it is; submission is *detected* from the
        confirmation page afterwards, never assumed from this click.
        """
        ...

    async def confirmation_text(self, page: Any) -> str:
        """The confirmation message the page shows, or ''."""
        ...

    async def detect_submission(self, page: Any) -> bool:
        """True when the page confirms the application was received."""
        ...


@runtime_checkable
class BrowserSession(Protocol):
    """The browser the application engine drives."""

    @property
    def session_id(self) -> SessionId:
        """The run this browser belongs to."""
        ...

    @property
    def is_attached(self) -> bool:
        """Whether a browser is open and reachable."""
        ...

    async def navigate(self, url: str) -> None:
        """Navigate, subject to the egress guard."""
        ...

    async def extract_form(self, *, step_index: int) -> ApplicationForm: ...

    async def upload_resume(self, *, resume_id: ResumeId) -> None:
        """Attach a stored resume. The caller never supplies a filesystem path."""
        ...

    async def fill_field(self, field_id: str, value: str) -> None: ...

    async def select_option(self, field_id: str, value: str) -> None: ...

    async def check_checkbox(self, field_id: str, checked: bool) -> None: ...

    async def navigate_next(self) -> ApplicationStep | None: ...

    async def capture_state(self, *, label: str) -> str:
        """Return a reference to a stored screenshot."""
        ...

    async def promote_to_headed(self) -> None:
        """Surface the real window so the user can solve an interrupt."""
        ...

    async def wait_for_user(self, *, reason: InterruptReason, prompt: str) -> None:
        """Block until the user signals the page is ready.

        `reason` is required rather than optional on purpose. This verb
        is a bare human-in-the-window handoff, not a detected interrupt,
        so it cannot infer one from the page the way the ATS adapter
        does. A caller that omits it would have to invent one, and an
        invented reason mislabels the `USER_INTERVENTIONS` metric and
        shows the candidate a prompt written for the wrong problem.
        """
        ...

    async def close(self) -> None: ...


# ---------------------------------------------------------------------------
# FX
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FXRate:
    """A rate plus the provenance that makes it auditable.

    `rate_timestamp` is when the provider published the rate, not when we
    fetched it. Persisting both matters: a stale rate must be detectable, and
    no conversion may be invented when a provider has no answer.
    """

    base: str
    quote: str
    rate: Decimal
    rate_timestamp: datetime
    source: str
    fetched_at: datetime

    @property
    def pair(self) -> str:
        return f"{self.base}/{self.quote}"


@runtime_checkable
class FXRateProvider(Protocol):
    """A source of exchange rates. No hard-coded rates anywhere."""

    name: str

    @property
    def requires_credentials(self) -> bool: ...

    async def is_configured(self) -> bool: ...

    async def get_rate(self, base: str, quote: str) -> FXRate | None:
        """Return the current rate, or None when unknown.

        None is a normal outcome, not an error: a missing EGP rate must
        produce `SALARY_UNKNOWN`, not an exception and never a guess.
        """
        ...

    async def supports(self, base: str, quote: str) -> bool: ...


# ---------------------------------------------------------------------------
# Documents, storage, crypto
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    """Extracted text plus whatever the parser could determine about it."""

    text: str
    page_count: int | None = None
    is_scanned: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class DocumentParser(Protocol):
    """Extract text from an uploaded document."""

    def supports(self, filename: str, content_type: str | None) -> bool: ...

    async def parse(self, data: bytes, *, filename: str) -> ParsedDocument:
        """Parse bytes. A scanned document is flagged, never OCR'd."""
        ...


@dataclass(frozen=True, slots=True)
class StoredObject:
    """Where a stored object lives. The caller gets a reference, not a path."""

    object_id: str
    size_bytes: int
    content_type: str
    content_hash: str
    created_at: datetime


@runtime_checkable
class Storage(Protocol):
    """Durable storage. Always encrypted at rest in the local backend."""

    async def put(
        self,
        data: bytes,
        *,
        content_type: str,
        owner: CandidateId,
        prefix: str,
    ) -> StoredObject: ...

    async def get(self, object_id: str, *, owner: CandidateId) -> bytes:
        """Fetch. Raises `BlockedError` when `owner` does not match."""
        ...

    async def delete(self, object_id: str, *, owner: CandidateId) -> None: ...

    async def exists(self, object_id: str, *, owner: CandidateId) -> bool: ...


@runtime_checkable
class SecretCipher(Protocol):
    """Envelope encryption for credentials and sensitive documents."""

    def encrypt(self, plaintext: str, *, context: str) -> str:
        """Return an opaque envelope; the plaintext is never recoverable from it."""
        ...

    def decrypt(self, envelope: str, *, context: str) -> str: ...


@runtime_checkable
class MasterKeyProvider(Protocol):
    """Supplies the master key, from the environment or the OS keyring."""

    def get_key(self) -> bytes: ...


@runtime_checkable
class CredentialStore(Protocol):
    """Credential references. Plaintext never leaves this port."""

    async def get(self, ref_id: str) -> str:
        """Resolve a `CredentialRef` to a secret, for the browser only."""
        ...

    async def exists(self, *, candidate_id: CandidateId, host: str, username: str) -> bool: ...


# ---------------------------------------------------------------------------
# Events, workflow, notifications
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DomainEvent:
    """Base event. `name` uses the spec §59 dotted vocabulary."""

    name: str
    occurred_at: datetime
    candidate_id: CandidateId
    payload: dict[str, Any] = field(default_factory=dict)
    trace_id: str | None = None
    application_id: ApplicationId | None = None
    job_id: JobId | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "occurred_at": self.occurred_at.isoformat(),
            "candidate_id": self.candidate_id,
            "payload": self.payload,
            "trace_id": self.trace_id,
            "application_id": self.application_id,
            "job_id": self.job_id,
        }


@runtime_checkable
class EventBus(Protocol):
    """Transport for domain events (SSE, cache invalidation, audit)."""

    async def publish(self, event: DomainEvent) -> None: ...

    def subscribe(
        self, *, candidate_id: CandidateId, event_names: Sequence[str] | None = None
    ) -> AsyncIterator[DomainEvent]: ...


@dataclass(frozen=True, slots=True)
class WorkflowStep:
    """A recorded step of a workflow run."""

    name: str
    step_index: int
    started_at: datetime
    finished_at: datetime | None = None
    status: Literal["PENDING", "RUNNING", "SUCCEEDED", "FAILED", "SKIPPED"] = "PENDING"
    error: str | None = None
    idempotency_key: str | None = None


@runtime_checkable
class WorkflowRunStore(Protocol):
    """Durable workflow progress.

    Celery starts and stops runs; LangGraph owns in-flight state; this records
    what happened for the UI and for crash recovery.
    """

    async def start(self, *, workflow_id: WorkflowId, kind: str) -> None: ...

    async def record_step(self, workflow_id: WorkflowId, step: WorkflowStep) -> None: ...

    async def finish(self, workflow_id: WorkflowId, *, status: str, error: str | None) -> None: ...

    async def is_paused(self, workflow_id: WorkflowId) -> bool: ...

    async def pause(self, workflow_id: WorkflowId, *, reason: str) -> None: ...

    async def resume(self, workflow_id: WorkflowId) -> None: ...


@runtime_checkable
class NotificationProvider(Protocol):
    """An outbound notification channel."""

    name: str

    async def send(
        self,
        *,
        recipient: str,
        subject: str,
        body: str,
        metadata: dict[str, Any] | None = None,
    ) -> None: ...


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller. v1 has exactly one."""

    candidate_id: CandidateId
    is_local: bool
    token_scopes: frozenset[str] = frozenset({"read", "write", "control"})
    #: The `users.id` behind the caller, `None` for the local single user.
    #: Accounts mode sets it, so a profile row can carry its owner; the
    #: default keeps every existing constructor call valid.
    user_id: str | None = None


@runtime_checkable
class AuthProvider(Protocol):
    """Authenticate a request. `LocalSingleUserAuth` now, OIDC later."""

    async def authenticate(self, headers: dict[str, str]) -> Principal | None: ...


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


class UnitOfWork(Protocol):
    """A single transaction boundary.

    Repositories are obtained from the UoW, never constructed directly, so a
    use case cannot accidentally commit half its work. Nesting is not
    supported: a nested use case must join the caller's transaction.
    """

    repositories: Any

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------


@runtime_checkable
class BudgetGuard(Protocol):
    """A hard cap on spend. Loops must terminate within it."""

    async def reserve(self, *, run_id: RunId, estimated_usd: Decimal) -> bool:
        """False when the reservation would exceed the cap."""
        ...

    async def settle(self, *, run_id: RunId, actual_usd: Decimal) -> None: ...

    async def remaining(self, run_id: RunId) -> Decimal: ...


# ---------------------------------------------------------------------------
# Application-level ports (domain services the use cases call)
# ---------------------------------------------------------------------------


class ApplicationStatus(StrEnum):
    """`applications.status` values. Enforced by the transition table."""

    DISCOVERED = "DISCOVERED"
    PLANNING = "PLANNING"
    GATHERING_CONTEXT = "GATHERING_CONTEXT"
    GENERATING_ANSWERS = "GENERATING_ANSWERS"
    VALIDATING = "VALIDATING"
    PREPARING = "PREPARING"
    READY_FOR_REVIEW = "READY_FOR_REVIEW"
    #: Where a dry run stops: the form is filled, the review page is
    #: screenshotted, and nothing was submitted. Deliberately *not*
    #: `READY_FOR_REVIEW` - the submit guards read that one member by
    #: identity, so a status a run reached without a candidate's review
    #: cannot be handed to the submission controller (spec §43).
    DRY_RUN_COMPLETED = "DRY_RUN_COMPLETED"
    SUBMITTING = "SUBMITTING"
    SUBMITTED = "SUBMITTED"
    SUBMISSION_UNCERTAIN = "SUBMISSION_UNCERTAIN"
    REJECTED = "REJECTED"
    DUPLICATE = "DUPLICATE"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    SKIPPED = "SKIPPED"
    USER_DECLINED = "USER_DECLINED"


class Event(StrEnum):
    """Events that move an application between states."""

    START_PLANNING = "start_planning"
    START_GATHERING = "start_gathering"
    START_GENERATING = "start_generating"
    START_VALIDATING = "start_validating"
    START_PREPARING = "start_preparing"
    READY_FOR_REVIEW = "ready_for_review"
    DRY_RUN_COMPLETED = "dry_run_completed"
    USER_APPROVED = "user_approved"
    START_SUBMITTING = "start_submitting"
    SUBMISSION_CONFIRMED = "submission_confirmed"
    SUBMISSION_UNVERIFIED = "submission_unverified"
    REJECT = "reject"
    MARK_DUPLICATE = "mark_duplicate"
    EXPIRE = "expire"
    FAIL = "fail"
    BLOCK = "block"
    SKIP = "skip"
    USER_DECLINED = "user_declined"
    RETRY = "retry"


@runtime_checkable
class ApplicationStateMachine(Protocol):
    """The only writer of `applications.status`."""

    async def transition(self, application_id: ApplicationId, event: Event) -> ApplicationStatus:
        """Apply `event`, or raise `PermanentError` and change nothing."""
        ...


class OperationMode(StrEnum):
    """How far a run may go.

    The four modes of spec §43, ordered by how much they are
    allowed to do, plus the opt-in fifth. They are a *ladder*, not
    a set of independent switches: each one is strictly more
    capable than the one before it.

    * ``SEARCH_ONLY`` discovers and scores postings. It opens no
      browser and creates no application.
    * ``PREPARE_ONLY`` builds a reviewable plan. Still no browser.
    * ``FILL_ONLY`` drives the form to the review page and stops.
    * ``REVIEW_AND_SUBMIT`` may submit, and even then only after
      an explicit approval event from the candidate.
    * ``AUTOPILOT`` may submit without a per-application approval,
      and exists only behind an explicit opt-in configuration and
      its own guardrails (daily cap, audit log, kill switch,
      stop-and-notify interrupts, dry-run). It is never the
      default.
    """

    SEARCH_ONLY = "SEARCH_ONLY"
    PREPARE_ONLY = "PREPARE_ONLY"
    FILL_ONLY = "FILL_ONLY"
    REVIEW_AND_SUBMIT = "REVIEW_AND_SUBMIT"
    AUTOPILOT = "AUTOPILOT"


@runtime_checkable
class JobRepository(Protocol):
    """Persistence for normalised jobs."""

    async def save_listing_details(self, record: JobRecord) -> JobRecord:
        """Update source details without replacing candidate workflow state."""
        ...

    async def compare_and_set_status(
        self,
        job_id: JobId,
        *,
        candidate_id: CandidateId,
        expected: JobStatus,
        status: JobStatus,
    ) -> JobRecord | None:
        """Change only workflow status, returning None if its prior state changed."""
        ...

    async def get(self, job_id: JobId, *, candidate_id: CandidateId) -> JobRecord | None: ...

    async def get_by_fingerprint(
        self, fingerprint: str, *, candidate_id: CandidateId
    ) -> JobRecord | None: ...

    async def add(self, record: JobRecord) -> JobRecord:
        """Insert a new job. A duplicate (candidate_id, fingerprint)
        is rejected: that pair is the dedup key, so a second insert
        is an error rather than a silent duplicate row."""
        ...

    async def upsert(self, record: JobRecord) -> JobRecord:
        """Insert or update by fingerprint. Returns the stored record."""
        ...

    async def list_for_candidate(
        self,
        *,
        candidate_id: CandidateId,
        status: JobStatus | None = None,
        source: str | None = None,
        search: str = "",
        remote_type: str | None = None,
        cursor: Cursor | None = None,
        limit: int = 100,
    ) -> Page[JobRecord]: ...

    async def list_by_status(
        self,
        *,
        candidate_id: CandidateId,
        status: JobStatus,
        source: str | None = None,
        posted_since: datetime | None = None,
        cursor: Cursor | None = None,
        limit: int = 50,
    ) -> Page[JobRecord]: ...


@runtime_checkable
class ApplicationRepository(Protocol):
    """Persistence for applications."""

    async def has_confirmed_submission(
        self, *, candidate_id: CandidateId, job_id: JobId
    ) -> bool: ...

    async def get(
        self, application_id: ApplicationId, *, candidate_id: CandidateId
    ) -> ApplicationRecord | None: ...

    async def get_by_id(self, application_id: ApplicationId) -> ApplicationRecord | None:
        """The application by id alone, with no candidate scope.

        The state machine is the only caller: it is the writer of
        `applications.status` and is handed an id, not a principal.
        """
        ...

    async def get_by_idempotency_key(
        self, *, candidate_id: CandidateId, idempotency_key: str
    ) -> ApplicationRecord | None:
        """The application a repeated request would collide with (spec §45).

        `(candidate_id, idempotency_key)` is the dedup key `create`
        rejects a duplicate on, so this is the lookup that lets a
        replayed POST return the application the first one made
        instead of failing. Candidate-scoped by construction: the key
        is only unique per candidate, so an unscoped lookup would let
        one candidate's key find another's row.
        """
        ...

    async def create(self, record: ApplicationRecord) -> ApplicationRecord: ...

    async def update(self, record: ApplicationRecord) -> ApplicationRecord:
        """Persist a record's mutable fields, status included."""
        ...

    async def compare_and_set_submitted(
        self,
        application_id: ApplicationId,
        *,
        expected_status: ApplicationStatus,
        submission_token: str,
        confirmation: Mapping[str, Any] | None = None,
    ) -> bool:
        """The double-submit guard. False means another actor already won.

        `confirmation` is the evidence the confirmed submission is
        remembered by: the URL, the timestamp, the screenshot and the
        confirmation text, persisted atomically with the status change
        so a later reader cannot see `SUBMITTED` without its proof.
        """
        ...

    async def append_attempt(self, application_id: ApplicationId, *, reason: str) -> int: ...

    async def record_failure_evidence(
        self,
        application_id: ApplicationId,
        *,
        evidence: Mapping[str, Any],
        error: str,
    ) -> None:
        """Persist what a failed submission left behind (spec §44).

        `evidence` is candidate data - a screenshot reference, a DOM
        snapshot, the error - and belongs in storage, never in a log
        line. `error` is the same message as plain text so an operator
        can find the failure without reading JSON. This writes no
        status: the state machine owns that, and the caller transitions
        first and records second.
        """
        ...

    async def list_by_status(
        self,
        *,
        candidate_id: CandidateId,
        status: ApplicationStatus | None = None,
        cursor: Cursor | None = None,
        limit: int = 50,
        sort: str = "created",
        job_id: JobId | None = None,
        company: str | None = None,
    ) -> Page[ApplicationRecord]: ...


@dataclass(frozen=True, slots=True)
class JobRecord:
    """A normalised job at the persistence boundary.

    The classification fields (`remote_type`, `employment_type`,
    `salary_period`) are stored as their string values, exactly
    as the `jobs` table stores them; the mapper is the boundary
    that converts between these strings and the domain enums.
    `salary` carries the full salary value object so a round
    trip loses nothing, while `salary_min`/`salary_max`/
    `salary_currency`/`salary_period` are the queryable
    projection of `salary.original` kept for SQL filtering.
    """

    id: JobId
    candidate_id: CandidateId
    fingerprint: str
    source: str
    external_id: str
    url: str
    title: str
    company: str
    company_normalized: str
    discovered_at: datetime
    description_text: str = ""
    location: tuple[str, ...] = ()
    remote_type: str = "UNKNOWN"
    employment_type: str = "UNKNOWN"
    seniority: Seniority = Seniority.UNKNOWN
    salary: SalaryInfo | None = None
    salary_min: MoneyLike | None = None
    salary_max: MoneyLike | None = None
    salary_currency: str | None = None
    salary_period: str = "UNKNOWN"
    salary_kind: str = "UNKNOWN"
    status: JobStatus = JobStatus.DISCOVERED
    posted_at: datetime | None = None
    tags: tuple[str, ...] = ()
    requirements: tuple[str, ...] = ()
    preferred_requirements: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    deadline: datetime | None = None
    apply_url: str | None = None
    easy_apply: bool | None = None
    raw_source_data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ApplicationRecord:
    """An application at the persistence boundary."""

    id: ApplicationId
    candidate_id: CandidateId
    job_id: JobId
    status: ApplicationStatus
    mode: OperationMode
    idempotency_key: str
    attempt: int
    submission_token: str
    created_at: datetime
    updated_at: datetime
    blocked_reason: str | None = None
    job_title: str | None = None
    company: str | None = None
    submitted_at: datetime | None = None
    confirmation_ref: str | None = None
    confirmation_evidence: Mapping[str, Any] | None = None
    status_changed_at: datetime | None = None
    plan_snapshot: Mapping[str, Any] | None = None


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


@runtime_checkable
class Registry(Protocol):
    """Plugin registration at startup (spec §58).

    The orchestrator resolves dependencies through this, so adding a source or
    an ATS adapter must not require editing the orchestrator.
    """

    def register_job_source(self, source: JobSource) -> None: ...

    def get_job_source(self, name: str) -> JobSource: ...

    def job_sources(self) -> Sequence[JobSource]: ...

    def register_ats(self, adapter: ATSAdapter) -> None: ...

    def ats_for(self, url: str) -> ATSAdapter | None: ...

    def register_fx_provider(self, provider: FXRateProvider) -> None: ...

    def register_notification_provider(self, provider: NotificationProvider) -> None: ...


# ---------------------------------------------------------------------------
# Resume selection
# ---------------------------------------------------------------------------


if typing.TYPE_CHECKING:
    from app.domain.job.salary import SalaryInfo
    from app.domain.resume.resume import Resume


@runtime_checkable
class ResumeSelectionStrategy(Protocol):
    """Picks the best resume for a job description.

    Selection is a domain decision: given the candidate's
    resumes and the text of a job description, return the
    resume that should be sent, or None when the candidate
    has none. Implementations must be deterministic: the same
    inputs must always yield the same resume, because
    re-running an application must not send a different CV.
    """

    async def select(self, job_description: str, resumes: tuple[Resume, ...]) -> Resume | None:
        """Return the best-matching resume, or None when `resumes` is empty."""
        ...


# ---------------------------------------------------------------------------
# Automation & Batch Runs (Plan 42)
# ---------------------------------------------------------------------------


@runtime_checkable
class AutomationPolicyRepository(Protocol):
    """Persistence for candidate automation policies (Plan 42)."""

    async def get_active(self, candidate_id: CandidateId) -> PolicyRecord | None: ...
    async def get_latest(self, candidate_id: CandidateId) -> PolicyRecord | None: ...
    async def lock_candidate(self, candidate_id: CandidateId) -> None: ...
    async def get(self, policy_id: str, *, candidate_id: CandidateId) -> PolicyRecord | None: ...
    async def create(self, record: PolicyRecord) -> PolicyRecord: ...
    async def update(self, record: PolicyRecord) -> PolicyRecord: ...
    async def list_active_for_scheduling(self) -> list[PolicyRecord]: ...


@runtime_checkable
class BatchRunRepository(Protocol):
    """Persistence for multi-job batch runs and child items (Plan 42)."""

    async def get(
        self, batch_run_id: BatchRunId, *, candidate_id: CandidateId
    ) -> BatchRunRecord | None: ...
    async def get_by_idempotency_key(
        self, *, candidate_id: CandidateId, idempotency_key: str
    ) -> BatchRunRecord | None: ...
    async def create(self, record: BatchRunRecord) -> BatchRunRecord: ...
    async def update(self, record: BatchRunRecord) -> BatchRunRecord: ...
    async def list_for_candidate(
        self, candidate_id: CandidateId, *, limit: int = 20
    ) -> list[BatchRunRecord]: ...
    async def create_item(self, item: BatchRunItemRecord) -> BatchRunItemRecord: ...
    async def update_item(self, item: BatchRunItemRecord) -> BatchRunItemRecord: ...
    async def list_items(self, batch_run_id: BatchRunId) -> list[BatchRunItemRecord]: ...


class SearchCampaignRepository(Protocol):
    async def create(self, campaign: SearchCampaign) -> SearchCampaign: ...
    async def get(
        self, campaign_id: str, *, candidate_id: CandidateId
    ) -> SearchCampaign | None: ...
    async def list_for_candidate(self, candidate_id: CandidateId) -> list[SearchCampaign]: ...
    async def page_for_candidate(
        self, candidate_id: CandidateId, *, after_id: str | None, limit: int
    ) -> list[SearchCampaign]: ...
    async def save(self, campaign: SearchCampaign, *, expected_revision: int) -> bool: ...


class AssistantThreadRepository(Protocol):
    """Persistence for assistant chat threads and messages (Plan 43 / Issue #2)."""

    async def get_thread(self, thread_id: uuid.UUID) -> AssistantThread | None: ...
    async def list_threads(
        self, candidate_id: str, *, limit: int = 50, offset: int = 0
    ) -> list[AssistantThread]: ...
    async def create_thread(self, thread: AssistantThread) -> AssistantThread: ...
    async def update_thread(self, thread: AssistantThread) -> AssistantThread: ...
    async def delete_thread(self, thread_id: uuid.UUID) -> bool: ...
    async def delete_all_for_candidate(self, candidate_id: str) -> int: ...
    async def add_message(self, message: ThreadMessage) -> ThreadMessage: ...
    async def save_message(self, message: ThreadMessage, *, candidate_id: str) -> ThreadMessage: ...
    async def list_messages(
        self, thread_id: uuid.UUID, *, limit: int = 100
    ) -> list[ThreadMessage]: ...


class ToolConnectionRepository(Protocol):
    """Persistence for external tool capabilities and credentials (Plan 43 / Issue #2)."""

    async def get_provider(
        self, service_type: ServiceType, provider_id: str, *, candidate_id: str
    ) -> ProviderPreference | None: ...
    async def list_providers(
        self, service_type: ServiceType, *, candidate_id: str
    ) -> list[ProviderPreference]: ...
    async def configure_provider(
        self, preference: ProviderPreference, *, candidate_id: str, expected_revision: int
    ) -> bool: ...

    async def get(
        self, service_type: ServiceType, *, candidate_id: str = "local-candidate"
    ) -> ConnectionCapability | None: ...
    async def list_all(
        self, *, candidate_id: str = "local-candidate"
    ) -> list[ConnectionCapability]: ...
    async def upsert(
        self, connection: ConnectionCapability, *, candidate_id: str = "local-candidate"
    ) -> ConnectionCapability: ...
    async def delete(
        self, service_type: ServiceType, *, candidate_id: str = "local-candidate"
    ) -> bool: ...


__all__ = [
    "UNKNOWN_THRESHOLD",
    "ATSAdapter",
    "ApplicationField",
    "ApplicationForm",
    "ApplicationRecord",
    "ApplicationRepository",
    "ApplicationStateMachine",
    "ApplicationStatus",
    "ApplicationStep",
    "AssistantThreadRepository",
    "AuthProvider",
    "AutoApplyMode",
    "AutomationPolicyRepository",
    "BatchItemStatus",
    "BatchRunId",
    "BatchRunItemRecord",
    "BatchRunRecord",
    "BatchRunRepository",
    "BatchRunStatus",
    "BrowserSession",
    "BudgetGuard",
    "CandidateId",
    "Clock",
    "Complexity",
    "ComplianceDecision",
    "CompliancePolicy",
    "ComplianceVerdict",
    "CredentialStore",
    "DocumentParser",
    "DomainEvent",
    "EmbeddingProvider",
    "Event",
    "EventBus",
    "FXRate",
    "FXRateProvider",
    "FieldKind",
    "IdGenerator",
    "InterruptReason",
    "JobQuery",
    "JobRecord",
    "JobRepository",
    "JobSource",
    "LLMMessage",
    "LLMProvider",
    "LLMPurpose",
    "LLMRequest",
    "LLMResponse",
    "LLMUsage",
    "LivenessProbe",
    "MasterKeyProvider",
    "Money",
    "NotificationProvider",
    "OperationMode",
    "Page",
    "ParsedDocument",
    "PolicyRecord",
    "Principal",
    "RandomSource",
    "RawJob",
    "Registry",
    "ResumeSelectionStrategy",
    "RetrievedChunk",
    "Retriever",
    "SecretCipher",
    "SourceResult",
    "StoredObject",
    "ToolConnectionRepository",
    "UnitOfWork",
    "ValidationRule",
    "ValidationRuleKind",
    "WebSearchProvider",
    "WorkflowRunStore",
    "WorkflowStep",
]
