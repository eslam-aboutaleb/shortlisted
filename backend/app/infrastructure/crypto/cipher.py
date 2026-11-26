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
    v1.<key_version>.<base64url(nonce)>.<base64url(ciphertext||tag)>

The second form is written once the active key is a later generation than the
first: the envelope then names the key generation it was sealed under, so
rotating `APP_SECURITY__MASTER_KEY` does not orphan it. Envelopes written
before that keep the shorter form and are read as version one.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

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

#: The generation the original envelope layout implies. Everything written
#: before a rotation is stamped with this by construction, and a provider that
#: holds only one key is on this generation.
DEFAULT_KEY_VERSION = 1

#: Rotation state, read here because `SecuritySettings` owns the single-key
#: contract and widening it is a schema change this plan does not make.
#: `APP_SECURITY__MASTER_KEY_VERSION` is the generation of the active key;
#: `APP_SECURITY__MASTER_KEY_HISTORY` is a JSON object mapping a generation
#: number to that generation's base64 key, and lists the ones still readable.
#: The OS keyring holds previous generations under `<account>-v<version>` for
#: the same purpose. Neither is required: unset means one key, version one.
_KEY_ENV = "APP_SECURITY__MASTER_KEY"
_KEY_VERSION_ENV = "APP_SECURITY__MASTER_KEY_VERSION"
_KEY_HISTORY_ENV = "APP_SECURITY__MASTER_KEY_HISTORY"

#: The key-version segment of an envelope: ASCII digits, and bounded so a
#: absurd value cannot become an int-sized lookup key.
_GENERATION_PATTERN = re.compile(r"[0-9]{1,9}")


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True, slots=True)
class MasterKey:
    """A 32-byte key plus the identifier of where it came from."""

    key: bytes
    key_version: int = DEFAULT_KEY_VERSION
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


@runtime_checkable
class VersionedMasterKeyProvider(Protocol):
    """A provider that can still read envelopes sealed under an older key.

    Rotation is read-and-rewrite, not re-encrypt-everything: the operator
    points the active key at a new generation, keeps the previous ones
    readable for a rotation window, and the envelope's own `key_version`
    selects which generation decrypts it. A provider without this can only
    read what it just wrote, so `AesGcmCipher` refuses an envelope whose
    generation it cannot resolve instead of trying the active key and hoping.
    """

    def get_key(self) -> MasterKey: ...

    def get_key_for_version(self, version: int) -> MasterKey | None:
        """The key stamped `version` in an envelope, or None when unknown."""
        ...


class EnvMasterKeyProvider:
    """Reads `APP_SECURITY__MASTER_KEY` (base64).

    `version` is the generation of this key, and `previous_keys` maps earlier
    generation numbers to their base64 key so envelopes written before a
    rotation still decrypt.
    """

    def __init__(
        self,
        encoded: str,
        *,
        version: int = DEFAULT_KEY_VERSION,
        previous_keys: Mapping[int, str] | None = None,
    ) -> None:
        self._encoded = encoded
        self._version = version
        self._previous = {int(key): value for key, value in (previous_keys or {}).items()}

    def get_key(self) -> MasterKey:
        return MasterKey(
            # The value being decoded is the master key itself; naming the
            # version variable here would send the operator to fix the wrong
            # setting.
            key=self._decode(self._encoded, label=_KEY_ENV),
            key_version=self._version,
            source="environment",
        )

    def get_key_for_version(self, version: int) -> MasterKey | None:
        if version == self._version:
            return self.get_key()
        encoded = self._previous.get(version)
        if encoded is None:
            return None
        return MasterKey(
            key=self._decode(encoded, label=f"master key for key version {version}"),
            key_version=version,
            source="environment",
        )

    def _decode(self, encoded: str, *, label: str) -> bytes:
        raw = encoded.strip()
        try:
            key = _b64d(raw)
        except Exception as exc:
            raise ConfigurationError(
                f"{label} must be base64; generate one with `openssl rand -base64 32`"
            ) from exc
        if len(key) != _KEY_BYTES:
            # Accept a raw 32-character string too: base64 of 32 bytes is 44
            # characters, and an operator pasting the raw bytes is common.
            if len(raw.encode()) == _KEY_BYTES:
                key = raw.encode()
            else:
                raise ConfigurationError(
                    f"{label} must decode to {_KEY_BYTES} bytes, got {len(key)}"
                )
        return key


class KeyringMasterKeyProvider:
    """Generates a key on first use and stores it in the OS keychain.

    Only used in `local`, where no key was configured. The key never reaches the
    filesystem, so a CV encrypted in a test cannot be decrypted by a leaked
    `.env`.

    Rotation keeps every generation that is still readable at its own account:
    the active key at `account`, an earlier generation at
    `<account>-v<version>`. Reading an older generation never generates one -
    a key the envelope was not sealed with would fail authentication anyway.
    """

    def __init__(
        self,
        service: str,
        account: str = "master-key",
        *,
        version: int = DEFAULT_KEY_VERSION,
    ) -> None:
        self._service = service
        self._account = account
        self._version = version

    def get_key(self) -> MasterKey:
        stored = self._read(self._account)
        if stored is not None:
            return self._master(stored, self._version)

        key = secrets.token_bytes(_KEY_BYTES)
        import keyring

        try:
            keyring.set_password(self._service, self._account, _b64e(key))
        except Exception as exc:
            raise ConfigurationError(
                "could not store the generated key in the OS keychain; set "
                "APP_SECURITY__MASTER_KEY explicitly"
            ) from exc
        return MasterKey(key=key, key_version=self._version, source="keyring")

    def get_key_for_version(self, version: int) -> MasterKey | None:
        if version == self._version:
            return self.get_key()
        stored = self._read(f"{self._account}-v{version}")
        return None if stored is None else self._master(stored, version)

    def _read(self, account: str) -> str | None:
        import keyring

        try:
            return keyring.get_password(self._service, account)
        except Exception as exc:
            raise ConfigurationError(
                "the OS keychain is unavailable; set APP_SECURITY__MASTER_KEY instead"
            ) from exc

    def _master(self, stored: str, version: int) -> MasterKey:
        try:
            key = _b64d(stored)
        except Exception as exc:
            raise ConfigurationError(
                f"the keychain entry for key version {version} is not base64 key material"
            ) from exc
        if len(key) != _KEY_BYTES:
            raise ConfigurationError(
                f"the keychain entry for key version {version} must decode to "
                f"{_KEY_BYTES} bytes, got {len(key)}"
            )
        return MasterKey(key=key, key_version=version, source="keyring")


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

        A key generation above the first is stamped into the envelope so the
        rotation that produced it can still read it back.
        """
        if not context:
            raise PermanentError("encryption context must not be empty")
        key = self._provider.get_key()
        nonce = os.urandom(_NONCE_BYTES)
        aad = context.encode("utf-8")
        blob = AESGCM(key.key).encrypt(nonce, plaintext.encode("utf-8"), aad)
        stamp = "" if key.key_version <= DEFAULT_KEY_VERSION else f".{key.key_version}"
        return f"{_ENVELOPE_VERSION}{stamp}.{_b64e(nonce)}.{_b64e(blob)}"

    def decrypt(self, envelope: str, *, context: str) -> str:
        """Recover the plaintext, or raise.

        A tag mismatch means either the wrong key or tampering; both are
        reported as a `BlockedError` because either way the ciphertext is not
        trustworthy. An envelope whose key generation this provider cannot
        resolve is the same refusal, and comes earlier: a key that is simply
        gone must never be reported as tampering, because the two have
        different remedies.
        """
        parts = envelope.split(".")
        if len(parts) not in {3, 4} or parts[0] != _ENVELOPE_VERSION:
            raise PermanentError(
                "malformed encryption envelope",
                details={"envelope_prefix": envelope[:8]},
            )
        if len(parts) == 4:
            generation = parts[1]
            if not _GENERATION_PATTERN.fullmatch(generation):
                raise PermanentError(
                    "malformed encryption envelope: the key version is not a number",
                    details={"envelope_prefix": envelope[:8]},
                )
            stamped_version = int(generation)
            nonce_b64, blob_b64 = parts[2], parts[3]
        else:
            # The original layout carries no stamp: it can only have been
            # written by the first generation.
            stamped_version = DEFAULT_KEY_VERSION
            nonce_b64, blob_b64 = parts[1], parts[2]
        try:
            nonce, blob = _b64d(nonce_b64), _b64d(blob_b64)
        except Exception as exc:
            raise PermanentError("malformed encryption envelope: bad base64") from exc

        key = self._key_for(stamped_version)
        try:
            plaintext = AESGCM(key).decrypt(nonce, blob, context.encode("utf-8"))
        except InvalidTag as exc:
            raise BlockedError(
                "decryption failed: wrong key, or the ciphertext was modified",
                details={"context": context},
                rule="cipher_auth_failure",
            ) from exc
        return plaintext.decode("utf-8")

    def _key_for(self, version: int) -> bytes:
        """Resolve the key an envelope was sealed under, or refuse.

        Fail-closed on purpose: a cipher that guessed would return plaintext
        from the wrong generation, which is indistinguishable from a decryption
        that succeeded and is exactly the silent failure this cipher exists to
        avoid.
        """
        provider = self._provider
        if isinstance(provider, VersionedMasterKeyProvider):
            master = provider.get_key_for_version(version)
            if master is None:
                raise BlockedError(
                    f"no master key is available for key version {version}; the "
                    "rotation window for that generation has closed",
                    details={"key_version": version},
                    rule="cipher_unknown_key_version",
                )
            return master.key

        active = provider.get_key()
        if active.key_version != version:
            raise BlockedError(
                f"no master key is available for key version {version}; this "
                "provider reads only the active generation",
                details={"key_version": version},
                rule="cipher_unknown_key_version",
            )
        return active.key


def build_cipher(settings: Settings) -> AesGcmCipher:
    """Pick a key provider appropriate to the environment.

    In `local` with no configured key, the OS keychain is used so the developer
    does not have to generate one before the app will start. Anywhere else a
    missing key is a hard startup failure.

    Rotation is opt-in: when `APP_SECURITY__MASTER_KEY_VERSION` names a
    generation above the first, the generations listed in
    `APP_SECURITY__MASTER_KEY_HISTORY` stay readable so existing resumes and
    credentials keep decrypting. Keys are read from the environment or the
    keychain and nowhere else, and are never logged or printed.
    """
    encoded = settings.security.master_key
    if encoded:
        version, history = _rotation_from_env()
        return AesGcmCipher(EnvMasterKeyProvider(encoded, version=version, previous_keys=history))
    if settings.environment == "local":
        version, _history = _rotation_from_env()
        return AesGcmCipher(
            KeyringMasterKeyProvider(settings.security.keyring_service, version=version)
        )
    raise ConfigurationError(
        "APP_SECURITY__MASTER_KEY is required outside the local environment "
        "(generate one with: openssl rand -base64 32)"
    )


def _rotation_from_env() -> tuple[int, dict[int, str]]:
    """Read the active key generation and the older ones still readable."""
    raw_version = os.environ.get(_KEY_VERSION_ENV, "").strip()
    version = DEFAULT_KEY_VERSION
    if raw_version:
        try:
            version = int(raw_version)
        except ValueError as exc:
            raise ConfigurationError(
                f"{_KEY_VERSION_ENV} must be a generation number, got {raw_version!r}"
            ) from exc

    history: dict[int, str] = {}
    raw_history = os.environ.get(_KEY_HISTORY_ENV, "").strip()
    if not raw_history:
        return version, history
    try:
        payload = json.loads(raw_history)
        generations = (
            {int(key): str(value) for key, value in payload.items()}
            if isinstance(payload, dict)
            else None
        )
    except (AttributeError, TypeError, ValueError) as exc:
        raise ConfigurationError(
            f"{_KEY_HISTORY_ENV} must be a JSON object of generation number to base64 key"
        ) from exc
    if generations is None:
        raise ConfigurationError(
            f"{_KEY_HISTORY_ENV} must be a JSON object of generation number to base64 key"
        )
    return version, generations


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
    "DEFAULT_KEY_VERSION",
    "AesGcmCipher",
    "EnvMasterKeyProvider",
    "KeyringMasterKeyProvider",
    "MasterKey",
    "VersionedMasterKeyProvider",
    "build_cipher",
    "derive_key",
    "fingerprint",
]
