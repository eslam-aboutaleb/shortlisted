"""Credential storage: AES-256-GCM envelopes over the `credentials` table.

A vendor password is the one value in this system that must never be
recoverable from anything but deliberate action, so the rules are narrow and
each one exists because of a specific way secrets leak:

* **The plaintext never reaches the database.** `EncryptedCredentialStore`
  encrypts through `infrastructure/crypto/cipher.py` (AES-256-GCM, a fresh
  nonce per write) and stores only the envelope.
* **The context is authenticated, not just the bytes.** The AAD binds an
  envelope to `credential:<candidate>:<host>:<username>`, so a row copied
  from one account cannot be replayed as another - the same property that
  stops a resume blob being pasted over a credential.
* **The reference, not the secret, is what travels.** Callers hold a
  reference id; `get` is the only way out of the port and it hands the
  plaintext straight to the browser.
* **A store never reveals what it holds.** `exists` answers yes or no, and
  the username is not secret - the password is. Nothing here logs, formats
  or reprs a secret, including in the errors it raises.

Persistence is a narrow protocol (`CredentialEnvelopeStore`) rather than a
hard-wired table: the SQL implementation lives with the rest of the
repositories, and the envelope shape is decided here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlparse

from app.domain.common.errors import BlockedError, PermanentError
from app.domain.common.ids import CandidateId
from app.domain.ports import SecretCipher

#: The AAD prefix every credential envelope is bound to. Distinct from the
#: resume context so a document envelope can never be read as a credential.
CREDENTIAL_CONTEXT_PREFIX = "credential"


def credential_context(*, candidate_id: CandidateId, host: str, username: str) -> str:
    """The authenticated context of one credential.

    Carries the triple rather than a bare reference id, so a row cannot be
    moved to another account, host or username and still decrypt.
    """
    return f"{CREDENTIAL_CONTEXT_PREFIX}:{candidate_id}:{host}:{username}"


def host_of(url: str) -> str:
    """The host a credential belongs to, normalised.

    Lower-cased and without a port: `HTTPS://Example.com:443/apply` and
    `https://example.com/login` are the same vendor, and treating them as
    two would create two credentials for one account.
    """
    parsed = urlparse(url if "://" in url else f"https://{url}")
    return (parsed.hostname or "").lower()


@dataclass(frozen=True, slots=True)
class CredentialEnvelope:
    """A stored credential as it exists on disk: ciphertext, never plaintext."""

    candidate_id: CandidateId
    host: str
    username: str
    secret_envelope: str
    encryption_context: str
    key_version: int = 1
    last_used_at: datetime | None = None

    @property
    def reference(self) -> str:
        """The reference callers hold: the account, not the secret."""
        return f"{self.candidate_id}:{self.host}:{self.username}"


@runtime_checkable
class CredentialEnvelopeStore(Protocol):
    """The encrypted rows. Implemented over `credentials` by the SQL layer."""

    async def put(self, envelope: CredentialEnvelope) -> CredentialEnvelope:
        """Insert or replace one row, keyed by (candidate, host, username)."""
        ...

    async def find(
        self, *, candidate_id: CandidateId, host: str, username: str
    ) -> CredentialEnvelope | None:
        """The stored row, or None when the candidate has no such credential."""
        ...

    async def touch(self, reference: str) -> None:
        """Record that a credential was just used, for the settings screen."""
        ...


class EncryptedCredentialStore:
    """The `CredentialStore` port, plus the reference a login wall needs.

    The domain port can resolve a reference and test for existence, but it
    cannot turn a (candidate, host, username) triple into a reference - and a
    login wall is described exactly that way. `reference()` closes that gap
    here, where the table that holds the mapping already lives.
    """

    def __init__(
        self,
        *,
        cipher: SecretCipher,
        envelopes: CredentialEnvelopeStore,
    ) -> None:
        self._cipher = cipher
        self._envelopes = envelopes

    async def store(
        self,
        *,
        candidate_id: CandidateId,
        url_or_host: str,
        username: str,
        secret: str,
    ) -> str:
        """Encrypt and store a credential; return its reference.

        The secret is validated before it is encrypted, so a blank password
        cannot be stored and then silently fail at the login wall.
        """
        host = host_of(url_or_host)
        if not host:
            raise PermanentError("a credential needs a host", details={"url": url_or_host})
        if not username.strip():
            raise PermanentError("a credential needs a username", details={"host": host})
        if not secret:
            raise PermanentError(
                "a stored credential cannot be empty", details={"host": host, "username": username}
            )
        context = credential_context(candidate_id=candidate_id, host=host, username=username)
        stored = await self._envelopes.put(
            CredentialEnvelope(
                candidate_id=candidate_id,
                host=host,
                username=username,
                secret_envelope=self._cipher.encrypt(secret, context=context),
                encryption_context=context,
            )
        )
        return stored.reference

    async def get(self, ref_id: str) -> str:
        """Resolve a reference to its secret, for the browser only.

        A missing reference and a failed authentication are different
        failures: the first is a bug in the caller, the second is a tampered
        or mis-keyed row, and the second must never return bytes.
        """
        parts = ref_id.split(":")
        if len(parts) != 3:
            raise PermanentError(
                "a credential reference must name its candidate, host and username",
                details={"segments": len(parts)},
            )
        candidate_id, host, username = parts
        envelope = await self._envelopes.find(
            candidate_id=CandidateId(candidate_id), host=host, username=username
        )
        if envelope is None:
            raise PermanentError(
                "no credential is stored for this reference",
                details={"host": host, "username": username},
            )
        await self._envelopes.touch(envelope.reference)
        return self._decrypt(envelope)

    async def exists(self, *, candidate_id: CandidateId, host: str, username: str) -> bool:
        """Whether a credential exists, without revealing anything about it."""
        envelope = await self._envelopes.find(
            candidate_id=candidate_id, host=host.lower(), username=username
        )
        return envelope is not None

    async def reference(self, *, candidate_id: CandidateId, host: str, username: str) -> str | None:
        """The reference for an account, or None when nothing is stored."""
        envelope = await self._envelopes.find(
            candidate_id=candidate_id, host=host.lower(), username=username
        )
        return None if envelope is None else envelope.reference

    def _decrypt(self, envelope: CredentialEnvelope) -> str:
        """Recover a secret, refusing an envelope bound to another account."""
        expected = credential_context(
            candidate_id=envelope.candidate_id,
            host=envelope.host,
            username=envelope.username,
        )
        if envelope.encryption_context != expected:
            raise BlockedError(
                "a stored credential is bound to a different account",
                details={"host": envelope.host, "username": envelope.username},
                rule="credential_context_mismatch",
            )
        return self._cipher.decrypt(envelope.secret_envelope, context=expected)


class InMemoryCredentialEnvelopeStore:
    """The envelope table, held in memory.

    Enough for tests and for a local run with no database; the SQL
    implementation maps the same rows onto `credentials`.
    """

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], CredentialEnvelope] = {}
        self.used: list[str] = []

    async def put(self, envelope: CredentialEnvelope) -> CredentialEnvelope:
        self._rows[(str(envelope.candidate_id), envelope.host, envelope.username)] = envelope
        return envelope

    async def find(
        self, *, candidate_id: CandidateId, host: str, username: str
    ) -> CredentialEnvelope | None:
        return self._rows.get((str(candidate_id), host, username))

    async def touch(self, reference: str) -> None:
        self.used.append(reference)


def describe(envelope: CredentialEnvelope) -> Mapping[str, Any]:
    """Everything about a stored credential that is safe to log.

    Deliberately returns no field a secret could reach: the envelope itself
    is ciphertext, but a settings screen has no use for it and an audit row
    has no business carrying it.
    """
    return {
        "host": envelope.host,
        "username": envelope.username,
        "key_version": envelope.key_version,
        "context": envelope.encryption_context,
    }


__all__ = [
    "CREDENTIAL_CONTEXT_PREFIX",
    "CredentialEnvelope",
    "CredentialEnvelopeStore",
    "EncryptedCredentialStore",
    "InMemoryCredentialEnvelopeStore",
    "credential_context",
    "describe",
    "host_of",
]
