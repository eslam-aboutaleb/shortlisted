"""Structured logging setup and the secret-redaction filter.

Two things happen here, and both are security-relevant:

* **Redaction.** Every credential-shaped string is replaced before it can reach
  a log file, an LLM prompt or a screenshot. The patterns cover API keys, bearer
  tokens, password fields, and long opaque strings. `tests/unit/infrastructure/
  test_logging_redaction.py` asserts a known secret never survives.
* **Correlation.** structlog context carries the fields from
  `TraceIdMiddleware` plus candidate/job/application ids.
"""

from __future__ import annotations

import dataclasses
import logging
import re
import sys
from typing import Any

import structlog

#: Applied to every log record and every LLM input. Order matters: the more
#: specific patterns run first so their replacement markers survive.
REDACTION_PLACEHOLDER = "[REDACTED]"

DEFAULT_REDACTION_PATTERNS: tuple[tuple[str, str], ...] = (
    # Authorization / bearer headers
    (
        r"(?i)\b(bearer|token|api[_-]?key|apikey|secret|password|passwd|pwd)\b\s*[:=]\s*\S+",
        r"\1=" + REDACTION_PLACEHOLDER,
    ),
    # An `Authorization: Bearer <token>` header line. The scheme word is
    # separated from the credential by a space, so the assignment pattern above
    # cannot see it and the raw token would reach the log intact.
    (
        r"(?i)\bauthorization\b\s*[:=]\s*(?:bearer|basic|digest|token)?\s*\S+",
        "authorization=" + REDACTION_PLACEHOLDER,
    ),
    # Provider key shapes, matched without needing the field name
    (r"\bsk-[A-Za-z0-9_\-]{16,}\b", REDACTION_PLACEHOLDER),
    (r"\bsk-ant-[A-Za-z0-9_\-]{16,}\b", REDACTION_PLACEHOLDER),
    (r"\bgh[pousr]_[A-Za-z0-9]{16,}\b", REDACTION_PLACEHOLDER),
    (r"\bAKIA[0-9A-Z]{16}\b", REDACTION_PLACEHOLDER),
    # JWTs
    (
        r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b",
        REDACTION_PLACEHOLDER,
    ),
    # cookie / session material
    (r"(?i)\b(sessionid|jsessionid|csrf[_-]?token)\s*[:=]\s*\S+", r"\1=" + REDACTION_PLACEHOLDER),
    # email addresses: PII that should not appear in a log line
    (r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b", REDACTION_PLACEHOLDER),
    # phone numbers (international-ish)
    (r"\+?\d[\d\s().\-]{8,}\d\b", REDACTION_PLACEHOLDER),
)

#: Field names whose *values* are always dropped, whatever they look like.
SENSITIVE_FIELDS = frozenset(
    {
        "api_key",
        "apikey",
        "token",
        "secret",
        "password",
        "passwd",
        "pwd",
        "authorization",
        "cookie",
        "set_cookie",
        "secret_envelope",
        "master_key",
        "credential",
        "credentials",
        "access_token",
        "refresh_token",
        "session_id",
        "email",
        "phone",
        "otp",
        "mfa_code",
    }
)


class Redactor:
    """Removes credential-shaped text from strings and mappings."""

    def __init__(self, extra_patterns: list[str] | None = None) -> None:
        self._patterns = [
            (re.compile(pattern), replacement)
            for pattern, replacement in DEFAULT_REDACTION_PATTERNS
        ]
        for pattern in extra_patterns or []:
            self._patterns.append((re.compile(pattern), REDACTION_PLACEHOLDER))

    def text(self, value: str) -> str:
        if not value:
            return value
        for pattern, replacement in self._patterns:
            value = pattern.sub(replacement, value)
        return value

    def value(self, key: str, item: Any) -> Any:
        """Redact one field. Sensitive names are dropped wholesale."""
        if key.lower() in SENSITIVE_FIELDS:
            return REDACTION_PLACEHOLDER
        if isinstance(item, str):
            return self.text(item)
        if isinstance(item, dict):
            return self.mapping(item)
        if isinstance(item, (list, tuple)):
            return [self.value(key, element) for element in item]
        return item

    def mapping(self, data: dict[str, Any]) -> dict[str, Any]:
        return {key: self.value(key, item) for key, item in data.items()}

    def messages(self, messages: list[Any]) -> list[Any]:
        """Redact an LLM message list, including its `content`."""
        out = []
        for message in messages:
            if hasattr(message, "model_dump"):
                data = message.model_dump()
            elif dataclasses.is_dataclass(message) and not isinstance(message, type):
                # `LLMMessage` is a dataclass, so it has no `model_dump`.
                # Flattening it here - rather than stringifying the whole
                # object - keeps the role/content shape the caller sent and
                # redacts only the content.
                data = dataclasses.asdict(message)
            elif isinstance(message, dict):
                data = dict(message)
            else:
                out.append(self.text(str(message)))
                continue
            data["content"] = self.text(str(data.get("content", "")))
            out.append(data)
        return out


def configure_logging(*, level: str = "INFO", fmt: str = "json") -> None:
    """Install the structlog pipeline. Idempotent."""
    renderer: Any = (
        structlog.processors.JSONRenderer()
        if fmt == "json"
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    shared: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    # The chain is replaced *in place*, never by assignment. `structlog.configure`
    # swaps the list object, and a module-level `structlog.get_logger()` proxy
    # that has already logged is bound to the list that was current when it
    # bound: keeping the old object pins that logger to the old renderer, so a
    # reconfiguration (the console format, a different level, a redaction
    # pattern) never reaches it. One list for the process is what makes
    # "Idempotent" true, and it is also what lets `structlog.testing.capture_logs`
    # - which mutates whichever list is current - see a module's log lines.
    processors = structlog.get_config()["processors"]
    processors.clear()
    processors.extend([*shared, renderer])
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
    # stdlib loggers (uvicorn, sqlalchemy, httpx) also flow through structlog so
    # a line from any of them carries the same fields.
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level.upper(), force=True)
    for name in ("uvicorn", "uvicorn.access", "sqlalchemy.engine", "httpx", "alembic"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True


#: Process-wide redactor. Tests may build their own with extra patterns.
redactor = Redactor()


__all__ = [
    "DEFAULT_REDACTION_PATTERNS",
    "REDACTION_PLACEHOLDER",
    "SENSITIVE_FIELDS",
    "Redactor",
    "configure_logging",
    "redactor",
]
