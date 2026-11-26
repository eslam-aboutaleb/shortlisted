"""Contract tests every `NotificationProvider` must pass (eng. spec §49, spec §60).

The base class pins the port's shape; the suites and the rules below pin the
behaviour. `FakeNotificationProvider` is the double the rest of the test suite
sends through, and `SmtpEmailProvider` and `TelegramProvider` are the two real
channels the notification port ships. All three are driven through an injected
transport, so this suite sends no email and calls no Bot API - and
`tests/contract/conftest.py` fails any test in this directory that opens a
socket, which is what makes that claim checkable rather than a promise.

Three questions every channel has to answer:

**Does it refuse what it should?** A channel that is switched off, or switched
on with nowhere to send, must refuse rather than half-deliver - and it must
refuse in the project's own taxonomy, because the dispatcher's retry budget is
decided by that taxonomy and not by the transport library's opinion. A refusal
also must not carry the channel's credential: the bot token lives in the URL
path, and `httpx` quotes the URL in its own exception messages.

**Is it deterministic?** The bytes handed to the transport are exactly the bytes
the caller passed: no timestamp, no message id, no re-rendering. Sending twice
puts the same thing on the wire twice, and the retry budget is spent from an
injected sleeper, so the attempt log is a function of the policy rather than of
how long the process happened to be running.

**Does it lie?** `name` names the channel that actually ran. The `recipient`
reaches the transport - the `To:` header, the `chat_id` in the URL - because a
channel that dropped it would still pass every "the stub was called" assertion
while delivering to nobody. And `metadata` is accepted and never forwarded: the
port carries it for the dispatcher's own bookkeeping, and a notification states
what happened and where to look rather than carrying the thing itself.

The rules at the bottom are one function per property, parametrised over all
three implementations, so no channel can satisfy the suite by inheriting a test
that happens to pass.
"""

from __future__ import annotations

import json
import smtplib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any, NoReturn

import httpx
import pytest

from app.config.settings import Settings
from app.domain.common.errors import DomainError, PermanentError, TransientError
from app.domain.ports import NotificationProvider
from app.infrastructure.notifications.dispatch import (
    Classification,
    DeliveryOutcome,
    DeliveryResult,
    NotificationDispatcher,
    classify_delivery_error,
)
from app.infrastructure.notifications.email import SmtpEmailProvider
from app.infrastructure.notifications.fake_notification import FakeNotificationProvider
from app.infrastructure.notifications.telegram import TelegramProvider

#: The payload every channel is handed. Fixed strings, because the point of
#: these assertions is what the transport received, not what was typed.
RECIPIENT = "candidate@test.invalid"
SUBJECT = "Ready for review: Senior Backend Engineer at Acme"
BODY = "Open /applications/1 to review Senior Backend Engineer at Acme."

#: Arabic and an emoji: a posting in Cairo is not ASCII, and a channel that
#: mangles it mangles the notification that matters.
UNICODE_BODY = "تم إرسال طلبك إلى Acme. 🎯"

#: A marker that reaches a channel in `metadata` and must not appear in the
#: payload. It stands in for the answer text and CV excerpts that `render`
#: refuses to include, and for the dispatcher's own bookkeeping.
METADATA_MARKER = "dispatch-row-4711"

#: Test credentials - neither reaches a server, because both channels are
#: driven through an injected transport. The bot credential has the shape the
#: Bot API expects, so the suite would still exercise the real URL layout.
BOT_CREDENTIAL = "000000000:contractTestTokenNotALiveCredential00"
SMTP_CREDENTIAL = "smtp-password-from-settings-not-a-secret"
SMTP_USERNAME = "agent"
SMTP_HOST = "smtp.test.invalid"
SMTP_FROM = "agent@test.invalid"

#: More than any suite below asks for, so a channel armed to fail stays armed
#: for a whole attempt sequence rather than recovering on its second try.
ENOUGH_FAILURES = 10


def _channel_settings(settings: Settings) -> Settings:
    """Settings with both channels switched on and addressed.

    Copied rather than mutated: the fixture is session-scoped, and a channel
    left enabled would leak into every other test in the run.
    """
    configured = settings.model_copy(deep=True)
    channel = configured.notifications
    channel.enabled = True
    channel.email_enabled = True
    channel.smtp_host = SMTP_HOST
    channel.smtp_from = SMTP_FROM
    channel.smtp_username = SMTP_USERNAME
    channel.smtp_password = SMTP_CREDENTIAL
    channel.telegram_enabled = True
    channel.telegram_bot_token = BOT_CREDENTIAL
    channel.telegram_chat_id = "chat-1"
    return configured


# ---------------------------------------------------------------------------
# Recording the two real transports
# ---------------------------------------------------------------------------


class _SmtpSession:
    """The `smtplib.SMTP` surface the provider uses, recorded not dialled."""

    def __init__(self, recorder: _RecordingSmtp) -> None:
        self._recorder = recorder

    def __enter__(self) -> _SmtpSession:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def starttls(self) -> None:
        self._recorder.events.append("starttls")

    def login(self, username: str, password: str) -> None:
        self._recorder.events.append(("login", username, password))

    def send_message(self, message: EmailMessage) -> None:
        self._recorder.messages.append(message)


class _RecordingSmtp:
    """The injected `connect` callable, plus the fault it should next raise."""

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []
        self.connections: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.events: list[Any] = []
        self.failure: BaseException | None = None

    def connect(self, *args: Any, **kwargs: Any) -> _SmtpSession:
        self.connections.append((args, kwargs))
        if self.failure is not None:
            raise self.failure
        return _SmtpSession(self)


class _TelegramExchange:
    """The Bot API, answered by a handler instead of by Telegram."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status: int = 200
        self.failure: BaseException | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        return httpx.Response(self.status, json={"ok": True})


# ---------------------------------------------------------------------------
# One observation of every implementation
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Wire:
    """What actually left the process for one send.

    `addressee` is the `To:` header or the `chat_id` in the URL - the value
    that decides who reads it. `segments` are the independently observed
    pieces of the payload, kept separate rather than pre-joined so that a
    channel which sent only one of them cannot pass by hiding the missing one
    inside a string the test assembled itself. `raw` is the whole serialised
    payload, so a channel cannot smuggle a field past `segments` by putting it
    somewhere the observation never looks.
    """

    addressee: str
    segments: tuple[str, ...]
    raw: str

    @property
    def text(self) -> str:
        return "\n".join(self.segments)


@dataclass(frozen=True, slots=True)
class _Channel:
    """One implementation plus the ways the suite has to interrogate it."""

    name: str
    provider: NotificationProvider
    #: What the transport saw. Fails the test if nothing was sent.
    wire: Callable[[], _Wire]
    #: How many times the transport was reached at all. Zero after a
    #: refusal; one after a connection failure, because a relay cannot be
    #: known to be down without asking it.
    attempts: Callable[[], int]
    #: Arm the next send to fail the way this transport really fails.
    break_next_send: Callable[[], None]
    #: The credential this channel holds, or `None` when it holds none.
    secret: str | None = None
    #: The same channel with its switch off, or `None` for a channel that has
    #: no switch - the fake is always on.
    switched_off: Callable[[Settings], NotificationProvider] | None = None
    #: The same channel, on and addressed to nobody. `recipient` is what a
    #: Telegram channel with no chat id needs; an SMTP channel is unaddressed
    #: by its host instead.
    unaddressed: Callable[[Settings], NotificationProvider] | None = None
    #: The `recipient` that channel must be handed to be told it has nobody.
    unaddressed_recipient: str = RECIPIENT


def _build_channel(name: str, settings: Settings) -> _Channel:
    if name == "fake":
        return _fake_channel()
    if name == "email":
        return _email_channel(_channel_settings(settings))
    if name == "telegram":
        return _telegram_channel(_channel_settings(settings))
    raise AssertionError(f"no channel is registered under {name!r}")


def _fake_channel() -> _Channel:
    provider = FakeNotificationProvider()

    return _Channel(
        name="fake",
        provider=provider,
        wire=lambda: _Wire(
            addressee=provider.sent[-1].recipient,
            segments=(provider.sent[-1].subject, provider.sent[-1].body),
            # The double's bookkeeping is its own record, not something it
            # sends, so `raw` is the message alone.
            raw=f"{provider.sent[-1].subject}\n{provider.sent[-1].body}",
        ),
        attempts=lambda: len(provider.sent),
        break_next_send=lambda: provider.fail_next(times=ENOUGH_FAILURES),
    )


def _email_channel(settings: Settings) -> _Channel:
    recorder = _RecordingSmtp()
    provider = SmtpEmailProvider(settings, connect=recorder.connect)

    def switched_off(base: Settings) -> NotificationProvider:
        off = _channel_settings(base)
        off.notifications.email_enabled = False
        return SmtpEmailProvider(off, connect=recorder.connect)

    def unaddressed(base: Settings) -> NotificationProvider:
        nowhere = _channel_settings(base)
        nowhere.notifications.smtp_host = ""
        return SmtpEmailProvider(nowhere, connect=recorder.connect)

    return _Channel(
        name="email",
        provider=provider,
        wire=lambda: _Wire(
            addressee=str(recorder.messages[-1]["To"]),
            segments=(
                str(recorder.messages[-1]["Subject"]),
                recorder.messages[-1].get_content(),
            ),
            raw=recorder.messages[-1].as_string(),
        ),
        attempts=lambda: len(recorder.messages),
        break_next_send=lambda: setattr(
            recorder,
            "failure",
            smtplib.SMTPServerDisconnected("the mail server hung up"),
        ),
        secret=SMTP_CREDENTIAL,
        switched_off=switched_off,
        unaddressed=unaddressed,
    )


def _telegram_channel(settings: Settings) -> _Channel:
    exchange = _TelegramExchange()
    client = httpx.AsyncClient(transport=httpx.MockTransport(exchange.handler))
    provider = TelegramProvider(settings, client=client)

    def last_request() -> httpx.Request:
        assert exchange.requests, "the channel transmitted nothing"
        return exchange.requests[-1]

    def switched_off(base: Settings) -> NotificationProvider:
        off = _channel_settings(base)
        off.notifications.telegram_enabled = False
        return TelegramProvider(off, client=client)

    def unaddressed(base: Settings) -> NotificationProvider:
        return TelegramProvider(_channel_settings(base), client=_refusing_client())

    return _Channel(
        name="telegram",
        provider=provider,
        wire=lambda: _Wire(
            addressee=last_request().url.params["chat_id"],
            segments=(json.loads(last_request().content)["text"],),
            raw=last_request().content.decode(),
        ),
        attempts=lambda: len(exchange.requests),
        break_next_send=lambda: setattr(
            exchange, "failure", httpx.ConnectError("api.telegram.org is unreachable")
        ),
        secret=BOT_CREDENTIAL,
        switched_off=switched_off,
        unaddressed=unaddressed,
        unaddressed_recipient="",
    )


CHANNEL_NAMES: tuple[str, ...] = ("fake", "email", "telegram")


@pytest.fixture(params=CHANNEL_NAMES)
def channel(request: pytest.FixtureRequest, settings: Settings) -> Iterator[_Channel]:
    """One channel per implementation, built after the environment is
    isolated so no `APP_*` value from the developer's machine can reach
    `Settings` and quietly address a real channel."""
    yield _build_channel(request.param, settings)


# ---------------------------------------------------------------------------
# The shared contract
# ---------------------------------------------------------------------------


class NotificationProviderContractTests:
    """The shared contract. A subclass sets `make_provider`."""

    provider: NotificationProvider
    make_provider: Callable[[Settings], NotificationProvider]

    @pytest.fixture(autouse=True)
    def _provider(self, settings: Settings) -> None:
        self.provider = self.make_provider(settings)

    async def test_name_is_a_non_empty_string(self) -> None:
        assert isinstance(self.provider.name, str)
        assert self.provider.name

    async def test_send_returns_none(self) -> None:
        assert await self._send() is None

    async def test_metadata_is_optional(self) -> None:
        """The port's default, so a caller with no bookkeeping still works."""
        assert (
            await self.provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
            is None
        )

    async def test_metadata_is_accepted(self) -> None:
        """Accepted is not the same as forwarded - the channel suite pins
        which of the two it is."""
        assert await self._send(metadata={"dispatch_row_id": METADATA_MARKER}) is None

    async def test_send_is_keyword_only(self) -> None:
        """Every caller writes the arguments by name in the port's order, so
        the shape of the signature is part of the contract."""
        with pytest.raises(TypeError):
            await self.provider.send(RECIPIENT, SUBJECT, BODY)

    async def test_the_port_is_runtime_checkable(self) -> None:
        assert isinstance(self.provider, NotificationProvider)

    async def _send(self, **metadata: Any) -> None:
        await self.provider.send(
            recipient=RECIPIENT,
            subject=SUBJECT,
            body=BODY,
            metadata=metadata or None,
        )


# ---------------------------------------------------------------------------
# The three implementations
# ---------------------------------------------------------------------------


class TestFakeNotificationProviderSatisfiesTheContract(
    NotificationProviderContractTests
):
    """The double the rest of the suite sends through."""

    make_provider = staticmethod(lambda _settings: FakeNotificationProvider())

    async def test_a_sent_notification_is_recorded_field_by_field(self) -> None:
        provider = FakeNotificationProvider()
        await provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
        assert provider.sent[0].recipient == RECIPIENT
        assert provider.sent[0].subject == SUBJECT
        assert provider.sent[0].body == BODY

    async def test_the_double_keeps_metadata_out_of_the_message(self) -> None:
        """The double is what a dozen other suites assert against, so its
        bookkeeping must not look like message content."""
        provider = FakeNotificationProvider()
        await provider.send(
            recipient=RECIPIENT,
            subject=SUBJECT,
            body=BODY,
            metadata={"dispatch_row_id": METADATA_MARKER},
        )
        assert provider.sent[0].metadata == {"dispatch_row_id": METADATA_MARKER}
        assert METADATA_MARKER not in provider.sent[0].body

    async def test_a_scripted_failure_is_a_taxonomy_error(self) -> None:
        """The double's failure has to be the real one, or every retry test
        written against the double is testing the double."""
        provider = FakeNotificationProvider()
        provider.fail_next()
        with pytest.raises(DomainError) as failure:
            await provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
        assert classify_delivery_error(failure.value) is Classification.TRANSIENT
        assert provider.sent == []


def _email_provider(settings: Settings) -> SmtpEmailProvider:
    return SmtpEmailProvider(
        _channel_settings(settings), connect=_RecordingSmtp().connect
    )


class TestSmtpEmailProviderSatisfiesTheContract(NotificationProviderContractTests):
    """The SMTP channel, over an injected `connect`."""

    make_provider = staticmethod(_email_provider)

    @pytest.fixture
    def recorder(self) -> _RecordingSmtp:
        return _RecordingSmtp()

    @pytest.fixture
    def provider_over(
        self, settings: Settings, recorder: _RecordingSmtp
    ) -> SmtpEmailProvider:
        return SmtpEmailProvider(_channel_settings(settings), connect=recorder.connect)

    async def test_the_configured_host_reaches_the_transport(
        self,
        settings: Settings,
        recorder: _RecordingSmtp,
        provider_over: SmtpEmailProvider,
    ) -> None:
        """`name` is "email" because an SMTP connection was opened - not
        because the class happens to be called that."""
        await provider_over.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
        assert len(recorder.connections) == 1
        host, port = recorder.connections[0][0][:2]
        assert host == SMTP_HOST
        assert port == settings.notifications.smtp_port

    async def test_the_message_is_addressed_and_labelled_exactly(
        self, recorder: _RecordingSmtp, provider_over: SmtpEmailProvider
    ) -> None:
        await provider_over.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
        message = recorder.messages[-1]
        assert message["To"] == RECIPIENT
        assert message["From"] == SMTP_FROM
        assert message["Subject"] == SUBJECT
        # RFC 2046: a text body is transmitted in lines, so the single trailing
        # newline is the mail format's, not the channel rewriting the message.
        assert message.get_content() == f"{BODY}\n"

    async def test_starttls_precedes_the_credential(
        self, recorder: _RecordingSmtp, provider_over: SmtpEmailProvider
    ) -> None:
        """A password sent over an unencrypted connection is a credential
        leaked to the network, so the ordering is part of the promise."""
        await provider_over.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
        assert recorder.events == [
            "starttls",
            ("login", SMTP_USERNAME, SMTP_CREDENTIAL),
        ]
        assert SMTP_CREDENTIAL not in str(recorder.messages[-1])

    async def test_an_unaddressed_channel_refuses_without_dialling(
        self, recorder: _RecordingSmtp, settings: Settings
    ) -> None:
        """A relay with no host has nowhere to go, so it must refuse rather
        than guess - and must not dial anything while refusing."""
        nowhere = _channel_settings(settings)
        nowhere.notifications.smtp_host = ""
        provider = SmtpEmailProvider(nowhere, connect=recorder.connect)
        with pytest.raises(PermanentError):
            await provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
        assert recorder.connections == []

    async def test_a_failed_connection_sends_no_message(
        self, recorder: _RecordingSmtp, provider_over: SmtpEmailProvider
    ) -> None:
        """The connection was attempted - you cannot learn a relay is down
        without asking - but nothing was handed to it."""
        recorder.failure = smtplib.SMTPServerDisconnected("the mail server hung up")
        with pytest.raises(smtplib.SMTPServerDisconnected):
            await provider_over.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
        assert len(recorder.connections) == 1
        assert recorder.messages == []

    async def test_a_transport_failure_reaches_the_caller_untranslated(
        self, recorder: _RecordingSmtp, provider_over: SmtpEmailProvider
    ) -> None:
        """This channel does not translate its own failures; the dispatcher
        does, through `translate`.

        Pinned because it is the one asymmetry between the two real channels -
        Telegram raises a `TransientError` here - and because the retry
        decision depends on `classify_delivery_error` reading whatever arrives.
        """
        recorder.failure = smtplib.SMTPServerDisconnected("the mail server hung up")
        with pytest.raises(smtplib.SMTPServerDisconnected) as failure:
            await provider_over.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
        assert classify_delivery_error(failure.value) is Classification.TRANSIENT


class TestTelegramProviderSatisfiesTheContract(NotificationProviderContractTests):
    """The Bot API channel, over `httpx.MockTransport`."""

    @pytest.fixture(autouse=True)
    def _provider(self, settings: Settings) -> None:
        self.exchange = _TelegramExchange()
        self.provider = TelegramProvider(
            _channel_settings(settings),
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(self.exchange.handler)
            ),
        )

    async def test_the_bot_api_endpoint_is_the_configured_one(self) -> None:
        """`name` is "telegram" because the request went to the Bot API."""
        await self.provider.send(recipient="chat-9", subject=SUBJECT, body=BODY)
        url = self.exchange.requests[-1].url
        assert url.host == "api.telegram.org"
        assert url.path == f"/bot{BOT_CREDENTIAL}/sendMessage"

    async def test_the_chat_id_in_the_url_is_the_argument_not_the_setting(self) -> None:
        """The argument is the address. A channel that sent every message to
        the configured chat would deliver one candidate's mail to another."""
        await self.provider.send(recipient="chat-9", subject=SUBJECT, body=BODY)
        assert self.exchange.requests[-1].url.params["chat_id"] == "chat-9"
        assert self.exchange.requests[-1].url.params["chat_id"] != "chat-1"

    async def test_the_subject_becomes_the_first_line_of_the_message(self) -> None:
        """Telegram has no subject line, so folding it in is the whole of the
        difference between this channel and email."""
        await self.provider.send(recipient="chat-1", subject=SUBJECT, body=BODY)
        text = json.loads(self.exchange.requests[-1].content)["text"]
        assert text == f"{SUBJECT}\n\n{BODY}"

    async def test_the_token_never_reaches_an_error(self) -> None:
        """The token is in the URL path and `httpx` quotes the URL in its own
        exception messages, so this is the one place a credential escapes by
        accident."""
        self.exchange.failure = httpx.ConnectError("api.telegram.org is unreachable")
        with pytest.raises(DomainError) as failure:
            await self.provider.send(recipient="chat-1", subject=SUBJECT, body=BODY)
        assert BOT_CREDENTIAL not in str(failure.value)
        assert BOT_CREDENTIAL not in str(getattr(failure.value, "details", None))

    async def test_a_transport_failure_reaches_the_caller_already_translated(
        self,
    ) -> None:
        """This channel does its own translation, so a caller never sees an
        `httpx` type."""
        self.exchange.failure = httpx.ConnectError("api.telegram.org is unreachable")
        with pytest.raises(TransientError):
            await self.provider.send(recipient="chat-1", subject=SUBJECT, body=BODY)

    async def test_a_revoked_token_is_permanent_and_is_not_retried(self) -> None:
        """A revoked token will never succeed, so retrying it is how a revoked
        token turns into a lockout."""
        self.exchange.status = 401
        with pytest.raises(PermanentError) as failure:
            await self.provider.send(recipient="chat-1", subject=SUBJECT, body=BODY)
        assert classify_delivery_error(failure.value) is Classification.PERMANENT


# ---------------------------------------------------------------------------
# Rules every channel answers to, one function each
# ---------------------------------------------------------------------------


async def test_the_recipient_reaches_the_transport(channel: _Channel) -> None:
    """The parameter that decides who reads the message.

    A channel that dropped `recipient` would still pass "the transport was
    called", and would deliver to nobody.
    """
    await channel.provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
    assert channel.wire().addressee == RECIPIENT


async def test_the_subject_and_the_body_reach_the_transport(channel: _Channel) -> None:
    await channel.provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
    wire = channel.wire()
    assert SUBJECT in wire.text
    assert BODY in wire.text
    assert SUBJECT in wire.raw
    assert BODY in wire.raw


async def test_a_unicode_body_reaches_the_transport_intact(channel: _Channel) -> None:
    """A posting in Cairo is not ASCII, and a mangled notification is worse
    than no notification."""
    await channel.provider.send(recipient=RECIPIENT, subject=SUBJECT, body=UNICODE_BODY)
    assert UNICODE_BODY in channel.wire().text


async def test_the_wire_is_byte_identical_on_a_repeated_send(channel: _Channel) -> None:
    """No timestamp, no message id, no re-rendering: the same input puts the
    same bytes on the wire twice."""
    await channel.provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
    first = channel.wire()
    await channel.provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
    assert channel.wire() == first


async def test_metadata_is_never_forwarded_to_the_wire(channel: _Channel) -> None:
    """A notification says what happened and where to look; it never carries
    the thing itself, and `metadata` is the easiest place to smuggle one."""
    await channel.provider.send(
        recipient=RECIPIENT,
        subject=SUBJECT,
        body=BODY,
        metadata={"dispatch_row_id": METADATA_MARKER},
    )
    wire = channel.wire()
    assert METADATA_MARKER not in wire.text
    assert METADATA_MARKER not in wire.raw
    assert METADATA_MARKER not in wire.addressee


async def test_a_transport_failure_is_classified_before_it_is_reported(
    channel: _Channel,
) -> None:
    """The dispatcher spends its retry budget on the taxonomy's opinion, so
    whatever a channel lets escape has to be readable by
    `classify_delivery_error`. It need not already be a `DomainError`: SMTP
    failures arrive as `smtplib` types and the classification is what the
    rest of the system runs on.
    """
    channel.break_next_send()
    with pytest.raises(Exception) as failure:
        await channel.provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
    assert classify_delivery_error(failure.value) is Classification.TRANSIENT


async def test_a_failure_raises_rather_than_reporting_a_delivery(
    channel: _Channel,
) -> None:
    """`send` returning means the channel accepted the message. A channel
    that dropped it quietly would leave the candidate believing a
    notification arrived."""
    channel.break_next_send()
    with pytest.raises(Exception):  # noqa: B017 - the type is the channel's business
        await channel.provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)


async def test_a_refusal_never_carries_the_channel_credential(
    channel: _Channel,
) -> None:
    """The bot token is in the URL path and the SMTP password is in the
    transport's own error text; neither may end up in a message that somebody
    stores, logs or forwards."""
    if channel.secret is None:
        pytest.skip("this channel holds no credential")
    channel.break_next_send()
    # Whatever the channel raises - a `DomainError` or a library type - is
    # what a log line or a notification row would carry.
    with pytest.raises(Exception) as failure:
        await channel.provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
    assert channel.secret not in str(failure.value)
    assert channel.secret not in str(getattr(failure.value, "details", None))
    assert channel.secret not in repr(failure.value)


async def test_a_channel_that_was_never_switched_on_refuses_without_transmitting(
    channel: _Channel, settings: Settings
) -> None:
    """Default-deny: a channel nobody turned on transmits nothing, and refuses
    permanently - retrying an off channel is how a retry loop becomes a denial
    of service against one's own mail server."""
    if channel.switched_off is None:
        pytest.skip("this channel has no switch")
    provider = channel.switched_off(settings)
    with pytest.raises(PermanentError) as refusal:
        await provider.send(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
    assert classify_delivery_error(refusal.value) is Classification.PERMANENT
    assert channel.attempts() == 0


async def test_an_unaddressed_channel_refuses_without_transmitting(
    channel: _Channel, settings: Settings
) -> None:
    """A Telegram chat with no id has nobody to tell and an SMTP relay with no
    host has nowhere to go: both must refuse rather than guess, and neither
    may reach its transport on the way to refusing."""
    if channel.unaddressed is None:
        pytest.skip("this channel is always addressed")
    provider = channel.unaddressed(settings)
    with pytest.raises(PermanentError) as refusal:
        await provider.send(
            recipient=channel.unaddressed_recipient, subject=SUBJECT, body=BODY
        )
    assert classify_delivery_error(refusal.value) is Classification.PERMANENT
    assert channel.attempts() == 0


async def test_a_refusal_spends_no_retry_budget(
    channel: _Channel, settings: Settings
) -> None:
    """A channel that refused is not a channel that might succeed later, so
    the dispatcher must make exactly one attempt and wait for nothing."""
    if channel.switched_off is None:
        pytest.skip("this channel has no switch")
    sleeper = _RecordingSleep()
    dispatcher = NotificationDispatcher(
        provider=channel.switched_off(settings), max_attempts=3, sleep=sleeper
    )
    result = await dispatcher.deliver(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
    assert result.outcome is DeliveryOutcome.PERMANENT_FAILURE
    assert result.attempts == 1
    assert result.sent is False
    assert sleeper.delays == []


async def test_the_attempt_log_is_reproducible(channel: _Channel) -> None:
    """The same channel, asked twice, produces the same evidence.

    Every field is compared - the outcome, the attempt count, and each
    attempt's number, classification, retry flag, error code and delay - so a
    classification that drifted, or a delay read from the wall instead of from
    the injected sleeper, fails here.
    """
    channel.break_next_send()
    first, second = await _deliver_twice(channel.provider)
    assert first == second
    assert first.outcome is DeliveryOutcome.EXHAUSTED
    assert first.attempts == 3
    assert [attempt.classification for attempt in first.attempt_log] == [
        Classification.TRANSIENT
    ] * 3


# ---------------------------------------------------------------------------
# The injected clock
# ---------------------------------------------------------------------------


class _RecordingSleep:
    """The injected clock: it records what it was asked to wait for."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


async def _deliver_twice(
    provider: NotificationProvider,
) -> tuple[DeliveryResult, DeliveryResult]:
    """Deliver through an always-failing channel, twice, on two clocks."""
    results: list[DeliveryResult] = []
    for _ in range(2):
        sleeper = _RecordingSleep()
        dispatcher = NotificationDispatcher(
            provider=provider, max_attempts=3, backoff_base_seconds=0.5, sleep=sleeper
        )
        results.append(
            await dispatcher.deliver(recipient=RECIPIENT, subject=SUBJECT, body=BODY)
        )
        # 0.5 then 1.0: the policy's own backoff, not the test's wall clock.
        assert sleeper.delays == [0.5, 1.0]
    return results[0], results[1]


def _refusing_client() -> httpx.AsyncClient:
    """An HTTP client that fails the test if it is asked to do anything."""

    def handler(request: httpx.Request) -> NoReturn:
        raise AssertionError(f"an unaddressed channel posted to {request.url.host}")

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))
