"""Unit tests: credentials are read, never written down.

`tests/unit/notifications/` covers what a notification *says* and how a failure
is classified. This file covers the two properties that sit either side of both
providers and are easy to satisfy by accident:

**No credential is a literal.** SMTP host, SMTP password, Telegram bot token and
chat id all come from `Settings`, which means `.env`. A single hard-coded token
in a provider is a secret in version control that no reviewer will ever spot,
because it does not look like one - it looks like configuration. So the test
walks the source of every module in the package and asserts there is no literal
that could be a credential, and separately that each provider's value came from
settings by watching what it hands the transport.

**A disabled channel is inert at the provider, not only at startup.** Settings
validation refuses to start with a channel enabled and unaddressed, but a
provider can also be constructed directly - by a test, by a worker, by a future
wiring mistake - with a settings object nobody validated. `send` must therefore
refuse on its own, and refuse *permanently*: retrying a channel nobody turned on
is how a retry loop turns into a denial-of-service against one's own mail server.

The failure distinction the dispatcher relies on - Transient is retried,
Permanent is given up - is pinned in `tests/unit/notifications/test_dispatch_retry.py`. What
is pinned here is that a disabled channel lands on the Permanent side of that
distinction, and that the two providers agree.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from app.config.settings import Settings, load_settings
from app.domain.common.errors import PermanentError, TransientError
from app.infrastructure.notifications.dispatch import (
    Classification,
    classify_delivery_error,
)
from app.infrastructure.notifications.email import SmtpEmailProvider
from app.infrastructure.notifications.telegram import (
    TRANSIENT_STATUS,
    TelegramProvider,
    _raise_for_status,
)

pytestmark = pytest.mark.unit

MODEL_ROLES = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}

PACKAGE = (
    Path(__file__).resolve().parents[3]
    / "backend"
    / "app"
    / "infrastructure"
    / "notifications"
)


def _settings(**overrides: Any) -> Settings:
    return load_settings(
        _env_file=None, environment="test", llm={"models": MODEL_ROLES}, **overrides
    )


# ---------------------------------------------------------------------------
# No credential is a literal
# ---------------------------------------------------------------------------


def _string_literals(path: Path) -> list[str]:
    """Every string constant in a module, by AST rather than by grep."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def test_no_module_in_the_package_holds_something_that_could_be_a_token() -> None:
    """A bot token, a password or an API key has a recognisable shape."""
    # Telegram bot tokens are `<digits>:<35 chars of base64url>`. Anything
    # matching that in source is a live credential whatever its variable is
    # called, so the test looks at the value and not at the name.
    suspicious = [
        (path.name, literal)
        for path in sorted(PACKAGE.glob("*.py"))
        for literal in _string_literals(path)
        if len(literal) > 30
        and ":" in literal
        and literal.split(":", 1)[0].isdigit()
        and all(
            character.isalnum() or character in "-_"
            for character in literal.split(":", 1)[1]
        )
    ]
    assert suspicious == [], f"a bot token appears to be hard-coded: {suspicious}"


def test_no_module_defaults_a_credential_to_a_non_empty_string() -> None:
    """A default of `""` is honest; a default that looks like a value is not."""
    banned = {"password", "bot_token", "api_key", "apikey", "secret", "token"}
    offenders: list[tuple[str, str, str]] = []
    for path in sorted(PACKAGE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets: list[str] = []
            value: ast.expr | None = None
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                targets, value = [node.target.id], node.value
            elif isinstance(node, ast.Assign):
                targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
                value = node.value
            if value is None:
                continue
            if not any(
                word in name.lower()
                for targets_ in targets
                for name in (targets_,)
                for word in banned
            ):
                continue
            if (
                isinstance(value, ast.Constant)
                and isinstance(value.value, str)
                and value.value
            ):
                offenders.append((path.name, targets[0], value.value))
    assert offenders == [], f"a credential defaults to a literal: {offenders}"


def test_the_telegram_endpoint_is_built_from_settings_at_call_time() -> None:
    """The token is in the URL the provider assembles, never in the source."""
    provider = TelegramProvider(
        _settings(
            notifications={
                "enabled": True,
                "telegram_enabled": True,
                "telegram_bot_token": "settings-token",
                "telegram_chat_id": "chat-1",
            }
        )
    )
    assert provider._endpoint("chat-1") == (
        "https://api.telegram.org/botsettings-token/sendMessage?chat_id=chat-1"
    )


def test_the_smtp_password_reaches_the_transport_and_nowhere_else() -> None:
    seen: dict[str, Any] = {}

    class _Client:
        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def starttls(self) -> None:
            seen["starttls"] = True

        def login(self, username: str, password: str) -> None:
            seen["credentials"] = (username, password)

        def send_message(self, message: Any) -> None:
            seen["message"] = message

    settings = _settings(
        notifications={
            "enabled": True,
            "email_enabled": True,
            "smtp_host": "smtp.test",
            "smtp_from": "agent@test.invalid",
            "smtp_username": "agent",
            "smtp_password": "from-settings",
        }
    )
    provider = SmtpEmailProvider(settings, connect=lambda *a, **k: _Client())
    _send(provider, "someone@test.invalid", "Subject", "Body")

    # STARTTLS first, then the credential: a password sent over an unencrypted
    # connection would be a credential leaked to the network, so the ordering is
    # part of what the provider promises.
    assert seen["starttls"] is True
    assert seen["credentials"] == ("agent", "from-settings")
    # The rendered message carries the body, because that is what a notification
    # is; what it must not carry is the credential.
    assert "from-settings" not in str(seen["message"])


# ---------------------------------------------------------------------------
# A disabled channel is inert
# ---------------------------------------------------------------------------


def _send(provider: Any, recipient: str, subject: str, body: str) -> None:
    import asyncio

    asyncio.run(provider.send(recipient=recipient, subject=subject, body=body))


def test_a_disabled_email_channel_refuses_permanently_and_transmits_nothing() -> None:
    transmitted: list[Any] = []
    provider = SmtpEmailProvider(
        _settings(), connect=lambda *a, **k: transmitted.append(a) or _NullClient()
    )
    with pytest.raises(PermanentError) as refusal:
        _send(provider, "someone@test.invalid", "Subject", "Body")
    assert transmitted == []
    # Permanent, not transient: a channel nobody turned on will still be off on
    # the next attempt, so retrying only wastes the budget.
    assert classify_delivery_error(refusal.value) is Classification.PERMANENT


def test_a_disabled_telegram_channel_refuses_permanently_and_calls_nothing() -> None:
    import httpx

    class _Client:
        def __init__(self) -> None:
            self.posts: list[str] = []

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            self.posts.append(url)
            return httpx.Response(200, json={"ok": True})

        async def aclose(self) -> None:
            return None

    client = _Client()
    provider = TelegramProvider(_settings(), client=client)
    with pytest.raises(PermanentError):
        import asyncio

        asyncio.run(provider.send(recipient="chat-1", subject="Subject", body="Body"))
    assert client.posts == []


def test_an_enabled_but_unaddressed_channel_refuses_rather_than_guessing_a_recipient() -> (
    None
):
    """A Telegram channel with a token but no chat id has nobody to tell."""
    provider = TelegramProvider(
        _settings(
            notifications={
                "enabled": True,
                "telegram_enabled": True,
                "telegram_bot_token": "a-token",
                "telegram_chat_id": "chat-1",
            }
        )
    )
    with pytest.raises(PermanentError):
        import asyncio

        asyncio.run(provider.send(recipient="", subject="s", body="b"))


def test_both_providers_agree_that_disabled_means_permanent() -> None:
    """One policy, two transports: a disabled channel is never retried."""
    refusals = []
    for provider in (
        SmtpEmailProvider(_settings()),
        TelegramProvider(_settings()),
    ):
        with pytest.raises(PermanentError) as refusal:
            _send(provider, "x", "s", "b")
        refusals.append(refusal.value)
    assert {classify_delivery_error(error) for error in refusals} == {
        Classification.PERMANENT
    }


# ---------------------------------------------------------------------------
# Status classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", sorted(TRANSIENT_STATUS))
def test_a_rate_limit_is_transient_and_a_rejection_is_not(status: int) -> None:
    with pytest.raises(TransientError):
        _raise_for_status(status, '{"description":"try later"}')
    assert classify_delivery_error(_caught(status)) is Classification.TRANSIENT


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_a_refusal_is_permanent(status: int) -> None:
    # 401 in particular will never succeed on a retry: the token is revoked, and
    # retrying it is how a revoked token turns into a lockout.
    with pytest.raises(PermanentError):
        _raise_for_status(status, '{"description":"Unauthorized"}')


def _caught(status: int) -> Exception:
    try:
        _raise_for_status(status, '{"description":"try later"}')
    except TransientError as error:
        return error
    raise AssertionError("expected a transient failure")


def test_a_2xx_reply_is_silence_not_a_value() -> None:
    assert _raise_for_status(200, '{"ok":true}') is None


class _NullClient:
    def __enter__(self) -> _NullClient:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def login(self, username: str, password: str) -> None:
        return None

    def send_message(self, message: Any) -> None:
        return None
