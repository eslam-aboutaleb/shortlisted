"""Authenticated encryption for stored documents and credentials.

AES-256-GCM throughout. The design points that matter:

* **A fresh nonce per encryption, never reused.** GCM reuses catastrophically
  with the same nonce, so the nonce comes from `os.urandom`, not a counter that
  a rollback could rewind.
* **AAD binds a ciphertext to its context.** A resume encrypted under
  `resume:<id>` cannot be replayed as a credential blob under `credential:<id>`.
* **The master key is never stored beside the data.** It comes from the
  environment, or from the OS keyring when unset locally.
* **Verification is authenticated.** A wrong key raises rather than returning
  garbage, so a tampered file is a loud failure.

Ciphertext layout (single ASCII string, safe in a text column and in a log):

    v1.<base64url(nonce)>.<base64url(ciphertext||tag)>
"""

from __future__ import annotations

import base64
import os
import secrets
from dataclasses import dataclass
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from app.config.settings import ConfigurationError, Settings
from app.domain.common.errors import BlockedError, PermanentError

_ENVELOPE_VERSION = "v1"
_NONCE_BYTES = 12  # 96 bits, the GCM-recommended size
_KEY_BYTES = 32  # AES-256
_KDF_ITERATIONS = 600_000  # OWASP 2023 guidance for PBKDF2-HMAC-SHA256


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True, slots=True)
class MasterKey:
    """A 32-byte key plus the identifier of where it came from."""

    key: bytes
    key_version: int = 1
    source: str = "environment"

    def __post_init__(self) -> None:
        if len(self.key) != _KEY_BYTES:
            raise ConfigurationError(
                f"master key must be {_KEY_BYTES} bytes for AES-256, got {len(self.key)}"
            )


class MasterKeyProvider(Protocol):
    def get_key(self) -> MasterKey:
        """Return the active master key."""
        ...


class EnvMasterKeyProvider:
    """Reads `APP_SECURITY__MASTER_KEY` (base64)."""

    def __init__(self, encoded: str) -> None:
        self._encoded = encoded

    def get_key(self) -> MasterKey:
        raw = self._encoded.strip()
        try:
            key = _b64d(raw)
        except Exception as exc:
            raise ConfigurationError(
                "APP_SECURITY__MASTER_KEY must be base64; generate one with "
                "`openssl rand -base64 32`"
            ) from exc
        if len(key) != _KEY_BYTES:
            # Accept a raw 32-character string too: base64 of 32 bytes is 44
            # characters, and an operator pasting the raw bytes is common.
            if len(raw.encode()) == _KEY_BYTES:
                key = raw.encode()
            else:
                raise ConfigurationError(
                    f"master key must decode to {_KEY_BYTES} bytes, got {len(key)}"
                )
        return MasterKey(key=key, source="environment")


class KeyringMasterKeyProvider:
    """Generates a key on first use and stores it in the OS keychain.

    Only used in `local`, where no key was configured. The key never reaches the
    filesystem, so a CV encrypted in a test cannot be decrypted by a leaked
    `.env`.
    """

    def __init__(self, service: str, account: str = "master-key") -> None:
        self._service = service
        self._account = account

    def get_key(self) -> MasterKey:
        import keyring

        try:
            stored = keyring.get_password(self._service, self._account)
        except Exception as exc:
            raise ConfigurationError(
                "the OS keychain is unavailable; set APP_SECURITY__MASTER_KEY instead"
            ) from exc

        if stored:
            return MasterKey(key=_b64d(stored), source="keyring")

        key = secrets.token_bytes(_KEY_BYTES)
        try:
            keyring.set_password(self._service, self._account, _b64e(key))
        except Exception as exc:
            raise ConfigurationError(
                "could not store the generated key in the OS keychain; set "
                "APP_SECURITY__MASTER_KEY explicitly"
            ) from exc
        return MasterKey(key=key, source="keyring")


class AesGcmCipher:
    """The `SecretCipher` port."""

    def __init__(self, key_provider: MasterKeyProvider) -> None:
        self._provider = key_provider

    @property
    def key_version(self) -> int:
        return self._provider.get_key().key_version

    def encrypt(self, plaintext: str, *, context: str) -> str:
        """Return an opaque envelope.

        `context` is authenticated but not encrypted, so a caller can see which
        kind of object this is without being able to swap one for another.
        """
        if not context:
            raise PermanentError("encryption context must not be empty")
        key = self._provider.get_key().key
        nonce = os.urandom(_NONCE_BYTES)
        aad = context.encode("utf-8")
        blob = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad)
        return f"{_ENVELOPE_VERSION}.{_b64e(nonce)}.{_b64e(blob)}"

    def decrypt(self, envelope: str, *, context: str) -> str:
        """Recover the plaintext, or raise.

        A tag mismatch means either the wrong key or tampering; both are
        reported as a `BlockedError` because either way the ciphertext is not
        trustworthy.
        """
        parts = envelope.split(".")
        if len(parts) != 3 or parts[0] != _ENVELOPE_VERSION:
            raise PermanentError(
                "malformed encryption envelope",
                details={"envelope_prefix": envelope[:8]},
            )
        _, nonce_b64, blob_b64 = parts
        try:
            nonce, blob = _b64d(nonce_b64), _b64d(blob_b64)
        except Exception as exc:
            raise PermanentError("malformed encryption envelope: bad base64") from exc

        key = self._provider.get_key().key
        try:
            plaintext = AESGCM(key).decrypt(nonce, blob, context.encode("utf-8"))
        except InvalidTag as exc:
            raise BlockedError(
                "decryption failed: wrong key, or the ciphertext was modified",
                details={"context": context},
                rule="cipher_auth_failure",
            ) from exc
        return plaintext.decode("utf-8")


def build_cipher(settings: Settings) -> AesGcmCipher:
    """Pick a key provider appropriate to the environment.

    In `local` with no configured key, the OS keychain is used so the developer
    does not have to generate one before the app will start. Anywhere else a
    missing key is a hard startup failure.
    """
    encoded = settings.security.master_key
    if encoded:
        return AesGcmCipher(EnvMasterKeyProvider(encoded))
    if settings.environment == "local":
        return AesGcmCipher(KeyringMasterKeyProvider(settings.security.keyring_service))
    raise ConfigurationError(
        "APP_SECURITY__MASTER_KEY is required outside the local environment "
        "(generate one with: openssl rand -base64 32)"
    )


def derive_key(passphrase: str, *, salt: bytes, iterations: int = _KDF_ITERATIONS) -> bytes:
    """PBKDF2 key derivation, for tests and for encrypting with a passphrase.

    Not used for the master key: that is generated from a CSPRNG, not derived.
    """
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=_KEY_BYTES, salt=salt, iterations=iterations)
    return kdf.derive(passphrase.encode("utf-8"))


def fingerprint(plaintext: str) -> str:
    """Content hash for dedup and for change detection.

    A plain SHA-256, not a keyed MAC: the same CV must hash identically across
    runs so `uq_resumes_candidate_id_content_hash` catches a re-upload.
    """
    import hashlib

    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


__all__ = [
    "AesGcmCipher",
    "EnvMasterKeyProvider",
    "KeyringMasterKeyProvider",
    "MasterKey",
    "build_cipher",
    "derive_key",
    "fingerprint",
]
