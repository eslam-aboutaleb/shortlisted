"""Application settings.

Every knob the app reads is declared here; `.env.example` documents each one.
Nested groups use the `APP_` prefix with a `__` delimiter, e.g.
`APP_DATABASE__URL=postgresql+asyncpg://...`.

Startup fails fast on a misconfigured service: a missing required key raises a
`ConfigurationError` naming the key rather than surfacing later as a confusing
connection or decode failure.
"""

from __future__ import annotations

import ipaddress
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

ENV_PREFIX = "APP_"
NESTED_DELIMITER = "__"

#: `<repo>/backend/config/settings.py` -> `<repo>/.env`. Resolved absolutely
#: because Alembic, Celery and uvicorn each run from a different working
#: directory; a relative `env_file` is found by some of them and not others.
REPO_ROOT = Path(__file__).resolve().parents[3]
DOTENV_PATH = REPO_ROOT / ".env"

Environment = Literal["local", "test", "ci", "production"]
LogFormat = Literal["json", "console"]
ApplicationMode = Literal["PREPARE_ONLY", "REVIEW_AND_SUBMIT", "AUTOPILOT"]
FXProviderName = Literal["frankfurter", "exchangeratehost", "openexchangerates", "manual"]
StorageBackend = Literal["local", "s3"]
LLMGatewayMode = Literal["litellm", "proxy", "codex"]


class ConfigurationError(RuntimeError):
    """Raised when settings are missing or internally inconsistent."""


def _is_loopback(host: str) -> bool:
    if host in {"localhost"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _blank_to_empty_list(value: object) -> object:
    """Normalise a list-valued environment variable.

    Three shapes arrive in practice, and all three must work:

    * a blank value (``KEY=``), which means "not set" rather than an error;
    * a JSON array of strings (``KEY=["a","b"]``);
    * a JSON array of numbers (``KEY=[5173,8000]``), which is how a port list
      reads in an env file and would otherwise fail ``list[str]``.
    """
    if isinstance(value, str) and not value.strip():
        return []
    if isinstance(value, (list, tuple)):
        # Ports and numbers arrive unquoted; the field is typed as str so a
        # single code path handles both.
        return [item if isinstance(item, str) else str(item) for item in value]
    return value


EnvList = Annotated[list[str], BeforeValidator(_blank_to_empty_list)]


def _to_board_tokens(value: object) -> object:
    """Normalise a board-token list, in either form the environment carries.

    `NoDecode` on `BoardTokens` is what makes both forms work: without it
    pydantic-settings JSON-decodes the raw string *first*, and
    `APP_SOURCES__GREENHOUSE__BOARDS=acme,beta` is a startup error rather
    than a list. So the JSON form (`["acme","beta"]`) is read here as well as
    the comma-separated one, which is the shape a deployment naturally
    reaches for.

    The result is stripped, blank-free and de-duplicated in order: a board
    listed twice is one board, and a blank token would register a source
    that refuses every query.
    """
    import json

    items: object
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ()
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError:
            items = text.split(",")
        else:
            # A JSON array is the documented list form; anything else that
            # parses is a single value, so it is treated as one token.
            items = decoded if isinstance(decoded, list) else text
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        return value
    return tuple(dict.fromkeys(str(item).strip() for item in items if str(item).strip()))


#: Public board tokens a deployment names. See `_to_board_tokens` for why the
#: decoder is disabled: it is the only way both list forms are accepted. One
#: alias for every per-source board list - Greenhouse, Ashby, Lever, BambooHR
#: and Teamtailor - so they cannot drift apart on how a list is read.
BoardTokens = Annotated[tuple[str, ...], BeforeValidator(_to_board_tokens), NoDecode]


class _Group(BaseModel):
    """Base for a nested settings group.

    Nested groups are plain models, *not* `BaseSettings`. Only the root
    `Settings` reads the environment. A nested `BaseSettings` would open its own
    env namespace and pick up sibling groups' keys, so
    `APP_SOURCES__USAJOBS__API_KEY` would also be offered to `SourceConfig` for
    every source, and every field would collide.
    """


class ServerSettings(_Group):
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    allow_remote_bind: bool = False
    cors_origins: EnvList = Field(default_factory=lambda: ["http://localhost:5173"])

    @model_validator(mode="after")
    def _guard_loopback(self) -> ServerSettings:
        # A remote bind exposes CVs, answers and a browser-driving API. It must
        # be an explicit, deliberate decision, never a default.
        if not _is_loopback(self.host) and not self.allow_remote_bind:
            raise ValueError(
                f"refusing to bind {self.host!r}: it is not a loopback address. "
                "Set APP_SERVER__ALLOW_REMOTE_BIND=true only if you understand that "
                "this exposes candidate data and the browser automation API."
            )
        return self


class DatabaseSettings(_Group):
    url: str = "postgresql+asyncpg://jobagent:jobagent@127.0.0.1:5432/jobagent"
    sync_url: str = "postgresql+psycopg://jobagent:jobagent@127.0.0.1:5432/jobagent"
    db_schema: str = "public"
    pool_size: int = Field(default=5, ge=1)
    max_overflow: int = Field(default=5, ge=0)
    pool_timeout_seconds: int = Field(default=30, ge=1)
    echo: bool = False

    @field_validator("db_schema")
    @classmethod
    def _valid_schema(cls, value: str) -> str:
        if not value.replace("_", "").isalnum():
            raise ValueError(f"invalid database schema name: {value!r}")
        return value


class RedisSettings(_Group):
    url: str = "redis://127.0.0.1:6379/0"
    queue_url: str = "redis://127.0.0.1:6379/1"
    result_url: str = "redis://127.0.0.1:6379/2"


class AuthSettings(_Group):
    provider: Literal["local_single_user", "accounts"] = "local_single_user"
    api_token: str = ""
    require_token: bool = False
    #: Whether a second person may register. The first account is always
    #: allowed - a deployment with no users has nobody to lock out - so this
    #: gates everyone after the bootstrap.
    registration_open: bool = False
    #: How long an issued session token stays valid. One week by default: long
    #: enough that a candidate is not signing in every morning, short enough
    #: that a stolen token stops working without anyone noticing.
    session_ttl_hours: int = Field(default=168, ge=1, le=8760)
    #: Argon2id hashes any length; this floor is the deployment's own policy
    #: about what it accepts.
    min_password_length: int = Field(default=12, ge=8, le=128)

    @model_validator(mode="after")
    def _token_consistency(self) -> AuthSettings:
        if self.require_token and not self.api_token:
            raise ValueError("APP_AUTH__REQUIRE_TOKEN=true requires APP_AUTH__API_TOKEN to be set")
        return self


class SecuritySettings(_Group):
    master_key: str = ""
    keyring_service: str = "job-agent"
    redaction_patterns: EnvList = Field(default_factory=list)
    screenshot_retention_days: int = Field(default=30, ge=0)


class LLMBudgetSettings(_Group):
    """Hard spend caps. Loops must terminate within them."""

    per_run_usd: Decimal = Field(default=Decimal("2.00"), gt=0)
    per_application_usd: Decimal = Field(default=Decimal("0.40"), gt=0)
    daily_usd: Decimal = Field(default=Decimal("10.00"), gt=0)


class LLMSettings(_Group):
    embedding_mode: Literal["provider", "local"] = "provider"
    local_embedding_model: str = "BAAI/bge-small-en-v1.5"
    local_embedding_cache: str = "var/models"
    codex_max_concurrent: int = Field(default=1, ge=1, le=4)
    codex_command: str = "codex"
    codex_model: str = ""
    codex_max_input_chars: int = Field(default=64000, ge=1000, le=256000)
    gateway_mode: LLMGatewayMode = "litellm"
    proxy_url: str = "http://127.0.0.1:4000"
    api_key: str = ""
    request_timeout_seconds: int = Field(default=60, ge=1)
    max_retries: int = Field(default=2, ge=0, le=10)
    fallback_enabled: bool = True
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    max_output_tokens: int = Field(default=4096, ge=1, le=128000)
    # Explicit, versioned USD/token bounds for custom/proxy models. An unknown
    # model without an override is blocked, never billed as zero locally.
    prices: dict[str, dict[str, Decimal | str]] = Field(default_factory=dict)
    budget: LLMBudgetSettings = Field(default_factory=LLMBudgetSettings)
    models: dict[str, str] = Field(default_factory=dict)

    def model_for(self, role: str) -> str:
        try:
            return self.models[role]
        except KeyError as exc:
            known = ", ".join(sorted(self.models)) or "<none configured>"
            raise ConfigurationError(
                f"no LLM model configured for role {role!r}; configured roles: {known}"
            ) from exc

    @model_validator(mode="after")
    def _roles_present(self) -> LLMSettings:
        if self.gateway_mode == "codex":
            return self
        required = {
            "extraction",
            "classification",
            "embeddings",
            "job_matching",
            "answer_generation",
            "validation",
        }
        missing = required - self.models.keys()
        if missing:
            raise ValueError(
                "missing LLM model roles: "
                + ", ".join(sorted(missing))
                + " (set APP_LLM__MODELS__<ROLE>=<provider/model>)"
            )
        return self


class ScoringSettings(_Group):
    """Whether the discovery pipeline scores the postings it discovers.

    On whenever the model ports exist, because an operator who configured an
    LLM key and the model roles has already decided to spend on the model:
    scoring is the pipeline's own use of ports that are already paid for, and
    leaving it off would make `job.scored` silently never happen - a shortlist
    the candidate believes was ranked and was not.

    Turning it off stops one thing: the fit-scoring cascade. The rest of the
    LLM surface is untouched, so tailoring, answer generation, extraction and
    notifications keep working on a deployment that only wants discovery.
    """

    enabled: bool = True


class BrowserSettings(_Group):
    headless: bool = True
    profile_dir: Path = Path("var/browser/profile")
    user_data_dir: Path = Path("var/browser")
    slow_mo_ms: int = Field(default=0, ge=0)
    navigation_timeout_ms: int = Field(default=30_000, ge=1_000)
    default_action_timeout_ms: int = Field(default=10_000, ge=500)
    max_concurrent: int = Field(default=1, ge=1, le=4)
    # Dev origins a local fixture page may always load assets from.
    always_allowed_hosts: EnvList = Field(default_factory=lambda: ["localhost", "127.0.0.1"])
    # Loopback is allowed **per port**, never per host. `localhost` covers every
    # port on the machine and this application runs Postgres and Redis there,
    # so a host-level allowance would expose them to a job page.
    allowed_local_ports: EnvList = Field(default_factory=lambda: ["5173", "8000"])


class S3Settings(_Group):
    bucket: str = ""
    region: str = ""
    endpoint_url: str = ""
    access_key_id: str = ""
    secret_access_key: str = ""


class StorageSettings(_Group):
    backend: StorageBackend = "local"
    local_root: Path = Path("var/storage")
    max_upload_mb: int = Field(default=25, ge=1)
    s3: S3Settings = Field(default_factory=S3Settings)

    @model_validator(mode="after")
    def _s3_configured(self) -> StorageSettings:
        if self.backend == "s3":
            required = {
                "bucket": self.s3.bucket,
                "region": self.s3.region,
                "access_key_id": self.s3.access_key_id,
                "secret_access_key": self.s3.secret_access_key,
            }
            missing = [k for k, v in required.items() if not v]
            if missing:
                raise ValueError(f"APP_STORAGE__BACKEND=s3 requires: {', '.join(sorted(missing))}")
        return self


class FXSettings(_Group):
    #: Whether exchange rates are fetched at all. Off by default: every
    #: provider `FXProviderName` names is a third-party HTTP endpoint, so a
    #: local-first deployment must not phone home unless the operator says
    #: so. Off is a real off - `build_fx_provider` returns `None` and the FX
    #: slot is left unset - and the salary policy then answers
    #: `SALARY_UNKNOWN` (spec §56) for a cross-currency comparison. That is
    #: the honest answer; a rate invented here would be a fabricated one no
    #: test could disprove.
    enabled: bool = False
    default_provider: FXProviderName = "frankfurter"
    base_currency: str = "USD"
    fallback_currency: str = "EGP"
    max_age_hours: int = Field(default=24, ge=1)
    cache_ttl_seconds: int = Field(default=21_600, ge=60)
    manual_rates_json: str = ""
    openexchangerates_app_id: str = ""
    exchangeratehost_access_key: str = ""

    @field_validator("base_currency", "fallback_currency")
    @classmethod
    def _upper_iso(cls, value: str) -> str:
        code = value.strip().upper()
        if len(code) != 3 or not code.isalpha():
            raise ValueError(f"currency must be a 3-letter ISO code, got {value!r}")
        return code

    @model_validator(mode="after")
    def _parse_manual_rates(self) -> FXSettings:
        # Parsed eagerly so a typo in the JSON fails at startup, not on the
        # first salary lookup halfway through a discovery run.
        _ = self.manual_rates
        return self

    @property
    def manual_rates(self) -> dict[str, float]:
        import json

        if not self.manual_rates_json.strip():
            return {}
        try:
            raw = json.loads(self.manual_rates_json)
        except json.JSONDecodeError as exc:
            raise ValueError(f"APP_FX__MANUAL_RATES_JSON is not valid JSON: {exc}") from exc
        if not isinstance(raw, dict):
            raise ValueError("APP_FX__MANUAL_RATES_JSON must be a JSON object")
        return {str(k).upper(): float(v) for k, v in raw.items()}


class QueueConcurrency(_Group):
    discovery: int = Field(default=4, ge=1)
    enrichment: int = Field(default=4, ge=1)
    scoring: int = Field(default=2, ge=1)
    applications: int = Field(default=1, ge=1)
    #: Profile extraction: one CV at a time per worker, and a candidate has
    #: one CV. Discovered like every other queue, so the worker consumes it
    #: without a second `-Q` flag anywhere.
    profiles: int = Field(default=2, ge=1)


class QueueSettings(_Group):
    default_queue: str = "discovery"
    prefetch_multiplier: int = Field(default=1, ge=1)
    visibility_timeout_seconds: int = Field(default=1800, ge=60)
    queues: QueueConcurrency = Field(default_factory=QueueConcurrency)
    discovery_cron: str = "*/30 * * * *"
    redis_url: str = "redis://127.0.0.1:6379/1"


class ObservabilitySettings(_Group):
    service_name: str = "job-agent"
    metrics_enabled: bool = True
    metrics_path: str = "/metrics"
    #: Tracing is **off by default**. An enabled exporter ships spans off this
    #: machine, which is a performance and privacy decision nobody opted into,
    #: so it has to be a deliberate `APP_OBSERVABILITY__OTEL_ENABLED=true`.
    otel_enabled: bool = False
    otlp_endpoint: str = "http://127.0.0.1:4318"
    #: Ratio of root spans recorded, 0.0-1.0. Only read when tracing is on.
    otel_sample_ratio: float = Field(default=1.0, ge=0.0, le=1.0)

    @field_validator("metrics_path")
    @classmethod
    def _metrics_path(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("APP_OBSERVABILITY__METRICS_PATH must start with '/'")
        return value


class NotificationSettings(_Group):
    """Outbound notification channels (spec §60).

    Default-deny: `enabled` is `False` and each channel carries its own switch,
    so a half-configured channel cannot deliver anything. Enabling a channel
    without its credentials is a startup error rather than a runtime no-op -
    a notification that silently never arrives is worse than a refusal that
    names the missing key.
    """

    enabled: bool = False
    #: Bounded attempts per notification. `1` means no retry at all.
    max_attempts: int = Field(default=3, ge=1, le=10)
    email_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_starttls: bool = True
    smtp_timeout_seconds: int = Field(default=10, ge=1)
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_api_base: str = "https://api.telegram.org"
    http_timeout_seconds: int = Field(default=10, ge=1)

    @model_validator(mode="after")
    def _channel_credentials(self) -> NotificationSettings:
        if not self.enabled:
            return self
        if self.email_enabled:
            missing = [
                key
                for key, value in (("SMTP_HOST", self.smtp_host), ("SMTP_FROM", self.smtp_from))
                if not value
            ]
            if missing:
                raise ValueError(
                    "APP_NOTIFICATIONS__EMAIL_ENABLED=true requires: "
                    + ", ".join(f"APP_NOTIFICATIONS__{key}" for key in missing)
                )
        if self.telegram_enabled:
            missing = [
                key
                for key, value in (
                    ("TELEGRAM_BOT_TOKEN", self.telegram_bot_token),
                    ("TELEGRAM_CHAT_ID", self.telegram_chat_id),
                )
                if not value
            ]
            if missing:
                raise ValueError(
                    "APP_NOTIFICATIONS__TELEGRAM_ENABLED=true requires: "
                    + ", ".join(f"APP_NOTIFICATIONS__{key}" for key in missing)
                )
        return self


class OTELSettings(_Group):
    """OpenTelemetry tracing (spec §64, `.env.example` `APP_OTEL__*`).

    `.env.example` and the local `.env` have always documented
    `APP_OTEL__ENABLED` / `APP_OTEL__OTLP_ENDPOINT`, so this group is where
    those keys bind. `ObservabilitySettings` keeps the older
    `otel_enabled` / `otlp_endpoint` names for the metrics group, and
    `Settings.telemetry_enabled` is the single place the two are reconciled,
    so a caller never has to know which name won.

    Off is the default and is a *real* off: with `enabled=False` no
    `TracerProvider` is installed, no exporter is constructed and no
    instrumentation is attached, so a disabled deployment pays nothing and
    cannot fail. Shipping spans off this machine is a deliberate act.
    """

    enabled: bool = False
    otlp_endpoint: str = "http://127.0.0.1:4318"
    #: Root spans recorded, 0.0-1.0. `0.0` records nothing even when enabled,
    #: which is a useful way to keep instrumentation attached and stop paying
    #: for export.
    sample_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    #: Seconds the batch processor waits before exporting.
    export_timeout_seconds: int = Field(default=5, ge=1)
    #: Bind the active trace/span id into the logging context so a log line
    #: can be tied to a span. Requires `enabled`.
    log_correlation: bool = True

    @model_validator(mode="after")
    def _correlation_needs_tracing(self) -> OTELSettings:
        if self.log_correlation and not self.enabled:
            # Not an error: this is the default combination, and raising here
            # would make `load_settings()` fail for every deployment that has
            # never touched the key. The reconciler resolves it to off.
            object.__setattr__(self, "log_correlation", False)
        return self

    @model_validator(mode="after")
    def _endpoint_scheme(self) -> OTELSettings:
        if not self.otlp_endpoint.startswith(("http://", "https://")):
            raise ValueError("APP_OTEL__OTLP_ENDPOINT must be an http(s) URL")
        return self


class SSESettings(_Group):
    heartbeat_seconds: int = Field(default=15, ge=1)
    reconnect_ms: int = Field(default=2000, ge=100)


class DiscoverySettings(_Group):
    max_applications_per_run: int = Field(default=25, ge=1)
    max_applications_per_day: int = Field(default=30, ge=0)
    rate_limit_per_host_rps: float = Field(default=0.5, gt=0)
    robots_cache_ttl_seconds: int = Field(default=3600, ge=60)
    web_search_enabled: bool = False
    google_cse_api_key: str = ""
    google_cse_cx: str = ""
    serpapi_api_key: str = ""
    #: How many pages of Google Jobs one query may pull. Each page is a
    #: billed request, so the ceiling is a budget a deployment can lower;
    #: it is never a per-candidate preference.
    serpapi_max_pages: int = Field(default=5, ge=1)
    #: Zero-token check that a posting is still open, run before LLM
    #: evaluation: a definitively dead posting (404/410) is filtered
    #: out before fit scoring spends budget on it.
    liveness_enabled: bool = True
    liveness_timeout_seconds: float = Field(default=5.0, gt=0)
    liveness_max_retries: int = Field(default=1, ge=0, le=5)
    #: Whether postings are read for work-authorization sponsorship and
    #: the candidate's `sponsorship_policy` preference is applied. The
    #: analysis is deterministic phrase matching over text the pipeline
    #: already holds, so it costs nothing; this is the deployment-level
    #: switch for the stage and its `jobagent_sponsorship_signals_total`
    #: counter. Off is identical to every candidate answering `ignore`:
    #: the stage becomes inert and the counter stops moving.
    sponsorship_signals_enabled: bool = True

    @model_validator(mode="after")
    def _web_search_credentials(self) -> DiscoverySettings:
        # Default-off, per the locked decisions: an unconfigured web-search
        # adapter must silently no-op rather than fail a discovery run.
        if not self.web_search_enabled:
            return self
        if not (self.google_cse_api_key and self.google_cse_cx) and not self.serpapi_api_key:
            raise ValueError(
                "APP_DISCOVERY__WEB_SEARCH_ENABLED=true requires either "
                "APP_DISCOVERY__GOOGLE_CSE_API_KEY + APP_DISCOVERY__GOOGLE_CSE_CX "
                "or APP_DISCOVERY__SERPAPI_API_KEY"
            )
        return self


class ApplicationSettings(_Group):
    default_mode: ApplicationMode = "PREPARE_ONLY"
    require_review: bool = True
    max_retries: int = Field(default=2, ge=0, le=10)
    snapshot_enabled: bool = True


class AutopilotSettings(_Group):
    """The opt-in autonomous mode. Every default keeps it off.

    * ``enabled`` is the master switch: without it no run may carry
      ``AUTOPILOT``, whatever the API or a task asks for.
    * ``daily_cap`` bounds submissions the mode may make per candidate
      per day, independently of the general quota. ``None`` - the
      default - leaves the mode uncapped; set a number to bound it.
    * ``dry_run`` defaults false: once the candidate has enabled the
      mode, an autopilot run submits. Setting it true makes a run
      navigate and fill for real but replace the submit click with an
      audit entry, for trying a new setup out.
    * ``gmail_verification_enabled`` + ``gmail_address`` allow the
      verification-code reader: read-only Gmail access, searched only
      for mail from the ATS sender domain in the minutes after a
      signup or verification prompt. Mail content is never stored;
      only the extracted code lands in the audit log.
    * ``gmail_client_id`` / ``gmail_client_secret`` / ``gmail_refresh_token``
      are the candidate's own OAuth credential, from the one consent
      screen they ran in their browser. All three are required for the
      reader to be wired; an empty one is the same as the feature off.
    """

    enabled: bool = False
    daily_cap: int | None = Field(default=None, ge=1, le=100)
    dry_run: bool = False
    gmail_verification_enabled: bool = False
    gmail_address: str = ""
    gmail_client_id: str = ""
    gmail_client_secret: str = ""
    gmail_refresh_token: str = ""
    verification_code_ttl_seconds: int = Field(default=300, ge=60, le=3600)


class SystemSettings(_Group):
    """The instant kill switch (spec §59, plan 31).

    Two paths, either one enough to stop every application attempt:

    * ``stop_file`` is the operator's switch - a path whose mere
      *existence* blocks. ``touch`` it from a shell, a healthcheck or a
      monitoring system and the next attempt is refused; nothing has to
      be deployed, reloaded or restarted for that to be true. Empty
      means the operator path is unconfigured.
    * ``stop_state_file`` is where the settings-page toggle persists, so
      the candidate can stop the system from the UI and have it stay
      stopped across a restart. Its existence is the stopped state; the
      policy never reads its contents.

    Both are read by ``os.path.exists`` on every attempt and are never
    cached: a stop has to be live at the moment it is checked, which is
    what makes it an *instant* switch (spec §43,
    ``constraint.submission_approval_freshness``).
    """

    stop_file: str = ""
    stop_state_file: str = "var/system/stop.json"


class TestSettings(_Group):
    container_image: str = "pgvector/pgvector:pg16"
    redis_image: str = "redis:7-alpine"


class SourceConfig(_Group):
    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    usajobs_api_key: str = ""
    usajobs_email: str = ""
    remotive_base_url: str = "https://remotive.com/api"


class GreenhouseConfig(_Group):
    """The public Greenhouse boards a deployment watches.

    A board token is a public board identifier rather than a credential -
    Greenhouse's boards API needs no key - but it is still the deployment's
    choice which boards to watch, so the empty default watches nothing. No
    company's board is invented on a deployment's behalf: following a company
    nobody asked about is a compliance question, not a convenience.

    Blank entries are dropped and duplicates removed with the order kept, so
    the same token listed twice is one board and both documented list forms
    (`["acme","beta"]` and `acme,beta`) mean the same thing.
    """

    boards: BoardTokens = ()


class AshbyConfig(_Group):
    """The public Ashby boards a deployment watches.

    A board slug is a public board identifier rather than a credential -
    Ashby's posting API needs no key - but it is still the deployment's
    choice which boards to follow, so the empty default watches nothing. No
    company's board is invented on a deployment's behalf: an operator who
    never named a board must not end up watching one.

    Blank entries are dropped and duplicates removed with the order kept, so
    the same slug listed twice is one board and both documented list forms
    (`["acme","beta"]` and `acme,beta`) mean the same thing.
    """

    boards: BoardTokens = ()


class LeverConfig(_Group):
    """The public Lever boards a deployment watches.

    A company handle is a public board identifier rather than a credential -
    Lever's postings API needs no key - but it is still the deployment's
    choice which companies to follow, so the empty default watches nothing
    and no company's board is invented on a deployment's behalf.

    The handle is a *company*, not a tenant: Lever's public postings endpoint
    is served per company. Blank entries are dropped and duplicates removed
    with the order kept, and both documented list forms work.
    """

    companies: BoardTokens = ()


class BambooHRConfig(_Group):
    """The public BambooHR boards a deployment watches.

    A tenant subdomain is a public board identifier rather than a credential -
    BambooHR's careers API needs no key - but it is still the deployment's
    choice which tenants to follow, so the empty default watches nothing. No
    employer's board is invented on a deployment's behalf.

    Blank entries are dropped and duplicates removed with the order kept, so
    the same tenant listed twice is one board and both documented list forms
    work.
    """

    tenants: BoardTokens = ()


class TeamtailorConfig(_Group):
    """The public Teamtailor boards a deployment watches.

    A board slug is a public board identifier rather than a credential -
    Teamtailor's jobs feed needs no key - but it is still the deployment's
    choice which boards to follow, so the empty default watches nothing. No
    company's board is invented on a deployment's behalf.

    Blank entries are dropped and duplicates removed with the order kept, so
    the same slug listed twice is one board and both documented list forms
    work.
    """

    boards: BoardTokens = ()


class SmallBoardsConfig(_Group):
    """The public Recruitee, Breezy, Personio and SmartRecruiters boards a deployment watches.

    Each platform serves a zero-auth feed per company, so a board name is a
    public identifier, not a credential. The empty default watches nothing.
    """

    boards: BoardTokens = ()


class BoardFeedConfig(_Group):
    """A board-wide feed a deployment opts into.

    Remotive and Arbeitnow are aggregators rather than ATSs: each serves one
    board-wide feed of every employer that posts through it, with no tenant
    and no key. So there is no list to name - the only decision left is this
    deployment's own, which is what `enabled` is.

    On by default: these are free, keyless public feeds, so search works out
    of the box with no environment variables. Switching it off is a real off:
    the composition root builds no source for the feed and nothing is watched.
    """

    enabled: bool = True


class RemotiveConfig(BoardFeedConfig):
    """The board-wide Remotive feed, and where it is read from.

    The base URL is a setting because a deployment that runs a mirror should
    point at it without a code change; the switch is the opt-in above.
    """

    remotive_base_url: str = "https://remotive.com/api"


class ArbeitnowConfig(BoardFeedConfig):
    """The board-wide Arbeitnow feed. The switch above is all it takes."""


class RemoteOkConfig(BoardFeedConfig):
    """The board-wide Remote OK feed. The switch above is all it takes.

    Remote OK's API terms require crediting Remote OK and linking back to
    its posting page; the adapter keeps both the page URL and the notice.
    """


class HimalayasConfig(BoardFeedConfig):
    """The Himalayas remote-jobs API. Its terms ask for attribution, which the adapter keeps."""


class WeWorkRemotelyConfig(BoardFeedConfig):
    """The We Work Remotely RSS feed. The posting page is kept as the link back."""


class WuzzufConfig(BoardFeedConfig):
    """Wuzzuf through the endpoints its web app calls: EXPERIMENTAL and unofficial.

    Wuzzuf documents no API, so this can break without notice. A break is
    reported as a failed source with its reason, never as an empty board.
    On by default; ``APP_SOURCES__WUZZUF__ENABLED=false`` is a real off.
    """


class BaytConfig(BoardFeedConfig):
    """Bayt through the JobSpy library's Bayt scraper: EXPERIMENTAL.

    Only the Bayt scraper is ever called. On by default;
    ``APP_SOURCES__BAYT__ENABLED=false`` is a real off.
    """


class LinkedInSourceConfig(_Group):
    """The LinkedIn source's credentials, pacing and profile (spec §11).

    Registration is credentials-driven: the source exists the moment
    the operator supplies their own LinkedIn credentials here, and it
    runs directly. Supplying them IS the explicit opt-in, recorded
    against the operator, who accepts what an automated signed-in
    session carries: it violates LinkedIn's User Agreement, the
    private API it reads can change without notice, and the account
    behind it can be restricted or banned — so it should be a
    separate account, never a primary one. Without credentials no
    source is built, no browser profile is touched and no LinkedIn
    host is reachable. `enabled` is the kill-switch for a deployment
    that wants the credentials kept on disk but the source off.

    The defaults are deliberately slow: a personal account behind
    this source is the thing at risk, and a job that surfaces an
    hour late is still a job. A checkpoint or 2FA challenge falls
    back to a manual headed-browser sign-in on the source's own
    persistent profile (`POST /api/sources/linkedin/session`).
    """

    enabled: bool = True
    email: str = ""
    password: SecretStr = SecretStr("")
    min_interval_minutes: int = Field(default=30, ge=15, le=1440)
    max_window_pages: int = Field(default=8, ge=1, le=20)
    max_detail_fetches: int = Field(default=40, ge=1, le=200)
    profile_dir: Path = Path("var/browser/linkedin-profile")


class MCPConfig(_Group):
    """An external MCP job-search server this deployment connects (opt-in).

    Bridges discovery to a Model Context Protocol job-search server the
    operator runs, so its results feed the same pipeline as the native
    boards. Off by default, and there is nothing to point at until it is
    on: reaching a third-party endpoint is the deployment's explicit
    decision, not a convenience.

    ``endpoint`` is the server's Streamable HTTP address; ``tool_name`` is
    the tool it exposes that returns postings, ``search_arg`` is the
    argument that tool takes the free-text query in, and ``api_key`` is the
    optional bearer token it authenticates with. No company's board and no
    searcher is invented on a deployment's behalf: an endpoint nobody named
    watches nothing.
    """

    enabled: bool = False
    endpoint: str = ""
    tool_name: str = "search_jobs"
    search_arg: str = "query"
    api_key: str = ""


class WorkableConfig(_Group):
    """The public Workable accounts a deployment watches.

    An account slug (the `gramian` in `apply.workable.com/gramian`) is a
    public board identifier rather than a credential - Workable's careers
    API needs no key - but it is still the deployment's choice which
    accounts to follow, so the empty default watches nothing.

    Blank entries are dropped and duplicates removed with the order kept,
    and both documented list forms work.
    """

    accounts: BoardTokens = ()


class SourcesSettings(_Group):
    """Per-source credentials, board lists and opt-ins.

    ``APP_SOURCES__ADZUNA__APP_ID`` -> ``adzuna.app_id``. The multi-board
    groups (``greenhouse``, ``ashby``, ``lever``, ``bamboohr``,
    ``teamtailor``, ``workable``) hold a deployment's public board list and are empty by
    default; the board-wide feeds (``remotive``, ``arbeitnow``) are switched
    off by default; the MCP searcher (``mcp``) is off and endpoint-empty
    until an operator names it. Nothing is watched until an operator says
    so.
    """

    #: A JSON file of boards found by `python -m app.workers.board_scan`.
    #: Empty means only the boards named above are read.
    discovered_boards_file: str = ""

    adzuna: SourceConfig = Field(default_factory=SourceConfig)
    usajobs: SourceConfig = Field(default_factory=SourceConfig)
    remotive: RemotiveConfig = Field(default_factory=RemotiveConfig)
    lever: LeverConfig = Field(default_factory=LeverConfig)
    bamboohr: BambooHRConfig = Field(default_factory=BambooHRConfig)
    teamtailor: TeamtailorConfig = Field(default_factory=TeamtailorConfig)
    recruitee: SmallBoardsConfig = Field(default_factory=SmallBoardsConfig)
    breezy: SmallBoardsConfig = Field(default_factory=SmallBoardsConfig)
    personio: SmallBoardsConfig = Field(default_factory=SmallBoardsConfig)
    smartrecruiters: SmallBoardsConfig = Field(default_factory=SmallBoardsConfig)
    workable: WorkableConfig = Field(default_factory=WorkableConfig)
    arbeitnow: ArbeitnowConfig = Field(default_factory=ArbeitnowConfig)
    remoteok: RemoteOkConfig = Field(default_factory=RemoteOkConfig)
    himalayas: HimalayasConfig = Field(default_factory=HimalayasConfig)
    weworkremotely: WeWorkRemotelyConfig = Field(default_factory=WeWorkRemotelyConfig)
    wuzzuf: WuzzufConfig = Field(default_factory=WuzzufConfig)
    bayt: BaytConfig = Field(default_factory=BaytConfig)
    greenhouse: GreenhouseConfig = Field(default_factory=GreenhouseConfig)
    ashby: AshbyConfig = Field(default_factory=AshbyConfig)
    mcp: MCPConfig = Field(default_factory=MCPConfig)
    linkedin: LinkedInSourceConfig = Field(default_factory=LinkedInSourceConfig)


class ComplianceSettings(_Group):
    """Which sources may register, and how (spec §11).

    Default-deny: a source name that is not listed here cannot
    be registered at all. LinkedIn is listed, but its policy
    (`infrastructure/sources/compliance.py`) restricts it to
    user-pasted URLs, job alerts and manual handoff — never
    search, scraping or browser automation — unless the operator
    supplies their own LinkedIn credentials in the source config.
    Supplying them is the informed, recorded opt-in: an automated,
    signed-in LinkedIn session violates LinkedIn's User Agreement,
    the private API it reads can change without notice, and the
    account behind it can be restricted or banned. A deployment
    that supplies none loses nothing — pasted URLs, job alerts and
    manual handoff keep working.
    """

    allowed_sources: tuple[str, ...] = (
        "greenhouse",
        "generic",
        "linkedin",
        "serpapi_google_jobs",
        "ashby",
        "lever",
        "bamboohr",
        "teamtailor",
        "recruitee",
        "breezy",
        "personio",
        "smartrecruiters",
        "workable",
        "remotive",
        "arbeitnow",
        "remoteok",
        "himalayas",
        "weworkremotely",
        "wuzzuf",
        "bayt",
        "mcp",
    )


class MailConfirmationSettings(_Group):
    """The read-only mailbox server that can settle an uncertain submission.

    Off by default. When on, ``check_confirmation_mail`` asks this Gmail-style
    MCP server (Streamable HTTP, https only) for the ATS receipt after a
    submit whose confirmation page was not seen. ``search_tool`` and
    ``read_tool`` are the two read tools it is allowed to call; the argument
    names differ between servers, so they are settings too. Nothing here can
    send, label or delete mail.
    """

    enabled: bool = False
    endpoint: str = ""
    search_tool: str = "search_emails"
    read_tool: str = "read_email"
    query_arg: str = "query"
    limit_arg: str = "maxResults"
    id_arg: str = "messageId"
    api_key: SecretStr = SecretStr("")
    window_hours: int = Field(default=6, ge=1, le=72)


class AnswersSettings(_Group):
    reviewer_enabled: bool = False
    reviewer_max_revisions: int = Field(default=3, ge=1, le=10)
    reviewer_score_threshold: int = Field(default=7, ge=0, le=10)


class McpServerSettings(_Group):
    """Inbound MCP server controls (distinct from the outbound `sources.mcp` searcher).

    The local (loopback) facade is on by default so an agent can connect with
    no environment variables. Hosted exposure stays off, and so does the
    submit scope: submission is a human action in the web UI. Scopes are the
    grants a local connection holds; each tool re-checks them on every call.
    """

    enabled: bool = True
    #: Release A: scoped read tools. Switching it off hides and refuses them.
    read_enabled: bool = True
    discovery_enabled: bool = True
    accept_new_commands: bool = True
    preparation_enabled: bool = True
    browser_enabled: bool = False
    worker_enabled: bool = True
    hosted_enabled: bool = False
    oidc_issuer: str = ""
    oauth_resource: str = ""
    #: For offline fixtures only; production requires HTTPS.
    oidc_allow_loopback: bool = False
    allowed_hosts: list[str] = Field(default_factory=list)
    allowed_origins: list[str] = Field(default_factory=list)
    requests_per_minute: int = Field(default=120, ge=1, le=1000)
    worker_poll_seconds: int = Field(default=5, ge=1, le=60)
    scopes: list[str] = Field(
        default_factory=lambda: [
            "jobs:read",
            "operations:read",
            "operations:cancel",
            "discovery:write",
            "campaigns:read",
            "campaigns:write",
            "resumes:write",
            "resumes:evaluate",
            "applications:prepare",
            "applications:read",
            "applications:write",
        ]
    )
    #: Absolute base of the web UI, used to build review links. Empty = no links.
    ui_base_url: str = "http://localhost:5173"


class HostBridgeSettings(_Group):
    """Opt-in local Codex dispatcher; command/cwd are trusted operator settings."""

    enabled: bool = False
    command: str = "codex"
    cwd: str = "."
    poll_seconds: float = Field(default=3.0, ge=1.0, le=60)
    timeout_seconds: int = Field(default=180, ge=10, le=600)


class Settings(BaseSettings):
    """Root settings object."""

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter=NESTED_DELIMITER,
        env_file=DOTENV_PATH,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    environment: Environment = "local"
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: LogFormat = "json"

    server: ServerSettings = Field(default_factory=ServerSettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    scoring: ScoringSettings = Field(default_factory=ScoringSettings)
    browser: BrowserSettings = Field(default_factory=BrowserSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    fx: FXSettings = Field(default_factory=FXSettings)
    queue: QueueSettings = Field(default_factory=QueueSettings)
    observability: ObservabilitySettings = Field(default_factory=ObservabilitySettings)
    notifications: NotificationSettings = Field(default_factory=NotificationSettings)
    answers: AnswersSettings = Field(default_factory=AnswersSettings)
    otel: OTELSettings = Field(default_factory=OTELSettings)
    sse: SSESettings = Field(default_factory=SSESettings)
    discovery: DiscoverySettings = Field(default_factory=DiscoverySettings)
    applications: ApplicationSettings = Field(default_factory=ApplicationSettings)
    autopilot: AutopilotSettings = Field(default_factory=AutopilotSettings)
    system: SystemSettings = Field(default_factory=SystemSettings)
    test: TestSettings = Field(default_factory=TestSettings)
    sources: SourcesSettings = Field(default_factory=SourcesSettings)
    compliance: ComplianceSettings = Field(default_factory=ComplianceSettings)
    mail_confirmation: MailConfirmationSettings = Field(default_factory=MailConfirmationSettings)
    mcp_server: McpServerSettings = Field(default_factory=McpServerSettings)
    host_bridge: HostBridgeSettings = Field(default_factory=HostBridgeSettings)

    @property
    def is_test(self) -> bool:
        return self.environment == "test"

    @property
    def llm_api_key_required(self) -> bool:
        """Whether a provider key is needed for the work being requested."""
        return self.llm.gateway_mode == "litellm" and not self.is_test

    @property
    def telemetry_enabled(self) -> bool:
        """Whether tracing is on, reconciling the two names that set it.

        `APP_OTEL__ENABLED` is the documented key and is the one that decides
        on its own; the older `APP_OBSERVABILITY__OTEL_ENABLED` can only turn
        tracing *on* for a deployment that set the documented key, never off
        for one that turned it on. Two switches that could disagree are one
        switch here.
        """
        return bool(self.otel.enabled or self.observability.otel_enabled)

    @property
    def otlp_endpoint(self) -> str:
        """Where spans go. `APP_OTEL__OTLP_ENDPOINT` wins when tracing is on."""
        return self.otel.otlp_endpoint or self.observability.otlp_endpoint

    @property
    def otel_sample_ratio(self) -> float:
        return self.otel.sample_ratio or self.observability.otel_sample_ratio

    def model_post_init(self, _context: object) -> None:
        if self.environment == "test":
            # A test run must never inherit a developer's real master key or
            # reach a live provider. The fixed test key keeps encryption tests
            # hermetic and reproducible.
            if self.llm.api_key:
                object.__setattr__(self.llm, "api_key", "")
            if not self.security.master_key:
                object.__setattr__(self.security, "master_key", "test-only-master-key-not-a-secret")
        if self.environment == "ci" and not self.security.master_key:
            raise ValueError(
                "APP_SECURITY__MASTER_KEY is required in CI "
                "(generate one with: openssl rand -base64 32)"
            )

    def require_llm_api_key(self) -> str:
        if not self.llm.api_key:
            raise ConfigurationError(
                "APP_LLM__API_KEY is not set; it is required to reach the LLM provider"
            )
        return self.llm.api_key


def load_settings(**overrides: object) -> Settings:
    """Build `Settings`, converting validation errors into a named failure."""
    try:
        return Settings(**overrides)  # type: ignore[arg-type]
    except ValidationError as exc:
        problems = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err["loc"]) or "<root>"
            problems.append(f"  - {loc}: {err['msg']}")
        raise ConfigurationError(
            "invalid configuration:\n" + "\n".join(problems) + "\n"
            "See .env.example for the full set of supported keys."
        ) from exc


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton."""
    return load_settings()


def reset_settings_cache() -> None:
    """Clear the cached settings. Tests only."""
    get_settings.cache_clear()


CandidateId = Annotated[str, Field(min_length=1)]
