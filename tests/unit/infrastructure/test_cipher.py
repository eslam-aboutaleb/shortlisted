"""Unit tests for the secret cipher and the master key (spec §26, §44).

Encryption is the one place where a silent failure is worse than a crash: a
ciphertext that decrypts to garbage, or one that decrypts under the wrong
context, is a resume replayed as someone else's credential. So what is pinned
here is the refusal behaviour, not the happy path the integration suites
already exercise through stored resumes:

* the envelope is `v1.<nonce>.<blob>` and anything else is rejected rather than
  partially parsed;
* the AAD really binds: a blob encrypted under one context does not decrypt
  under another, even with the correct key;
* a wrong key or a modified byte is a `BlockedError` (untrustworthy), not a
  `PermanentError` (retrying would not help) and not garbage plaintext;
* `build_cipher` refuses to start outside `local` without a configured key, so a
  deployment cannot silently run on a generated one.
"""

from __future__ import annotations

import base64
from typing import Any, ClassVar

import pytest

from app.config.settings import ConfigurationError, Settings
from app.domain.common.errors import BlockedError, PermanentError
from app.infrastructure.crypto.cipher import (
    AesGcmCipher,
    EnvMasterKeyProvider,
    KeyringMasterKeyProvider,
    MasterKey,
    build_cipher,
    derive_key,
    fingerprint,
)

pytestmark = pytest.mark.unit

#: A fixed key. The assertions are about the envelope's behaviour, so a random
#: key would only make failures irreproducible.
KEY = bytes(range(32))
KEY_B64 = base64.urlsafe_b64encode(KEY).decode().rstrip("=")


class _StaticProvider:
    """A provider that always answers with the same key."""

    def __init__(self, key: bytes = KEY) -> None:
        self._key = key

    def get_key(self) -> MasterKey:
        return MasterKey(key=self._key, source="test")


class TestMasterKey:
    def test_a_key_of_the_wrong_length_is_refused(self) -> None:
        with pytest.raises(ConfigurationError):
            MasterKey(key=b"too-short")

    def test_the_source_defaults_to_the_environment(self) -> None:
        assert MasterKey(key=KEY).source == "environment"


class TestEnvMasterKeyProvider:
    def test_a_base64_key_is_accepted(self) -> None:
        assert EnvMasterKeyProvider(KEY_B64).get_key().key == KEY

    def test_surrounding_whitespace_is_tolerated(self) -> None:
        """Operators paste keys with a trailing newline."""
        assert EnvMasterKeyProvider(f"  {KEY_B64}\n").get_key().key == KEY

    def test_a_raw_32_byte_string_is_accepted(self) -> None:
        """`openssl rand -base64 32` is the documented form, but a pasted raw
        32-character string is a common mistake worth supporting rather than
        failing at startup."""
        raw = "0123456789abcdef0123456789abcdef"

        assert EnvMasterKeyProvider(raw).get_key().key == raw.encode()

    def test_a_key_of_the_wrong_length_is_refused(self) -> None:
        short = base64.urlsafe_b64encode(b"0123456789").decode().rstrip("=")

        with pytest.raises(ConfigurationError):
            EnvMasterKeyProvider(short).get_key()


class TestKeyringMasterKeyProvider:
    def test_a_stored_key_is_reused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import keyring

        monkeypatch.setattr(keyring, "get_password", lambda *_args: KEY_B64)

        master = KeyringMasterKeyProvider("job-agent").get_key()

        assert master.key == KEY
        assert master.source == "keyring"

    def test_a_missing_key_is_generated_once_and_stored(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import keyring

        stored: list[str] = []
        monkeypatch.setattr(keyring, "get_password", lambda *_args: None)
        monkeypatch.setattr(
            keyring, "set_password", lambda *_args: stored.append(_args[-1])
        )

        master = KeyringMasterKeyProvider("job-agent").get_key()

        assert len(master.key) == 32
        assert stored, "the generated key was persisted, not regenerated next run"

    def test_an_unavailable_keychain_is_a_named_configuration_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A locked keychain must say what to do, not raise a driver error."""
        import keyring

        def explode(*_args: Any) -> str:
            raise RuntimeError("keychain locked")

        monkeypatch.setattr(keyring, "get_password", explode)

        with pytest.raises(ConfigurationError, match="keychain"):
            KeyringMasterKeyProvider("job-agent").get_key()


class TestAesGcmCipher:
    def test_a_round_trip_recovers_the_plaintext(self) -> None:
        cipher = AesGcmCipher(_StaticProvider())

        envelope = cipher.encrypt("Eslam's CV text", context="resume:r1")

        assert cipher.decrypt(envelope, context="resume:r1") == "Eslam's CV text"

    def test_the_envelope_is_versioned_and_dotted(self) -> None:
        envelope = AesGcmCipher(_StaticProvider()).encrypt("x", context="resume:r1")

        assert envelope.startswith("v1.")
        assert len(envelope.split(".")) == 3

    def test_two_encryptions_of_the_same_text_differ(self) -> None:
        """A fresh nonce per call: identical plaintext must not produce an
        identical envelope, or the ciphertext leaks that two records match."""
        cipher = AesGcmCipher(_StaticProvider())

        first = cipher.encrypt("same", context="resume:r1")
        second = cipher.encrypt("same", context="resume:r1")

        assert first != second

    def test_an_empty_context_is_refused(self) -> None:
        with pytest.raises(PermanentError):
            AesGcmCipher(_StaticProvider()).encrypt("x", context="")

    def test_the_context_binds_the_ciphertext(self) -> None:
        """A blob encrypted for a resume cannot be replayed as a credential."""
        cipher = AesGcmCipher(_StaticProvider())
        envelope = cipher.encrypt("secret", context="resume:r1")

        with pytest.raises(BlockedError):
            cipher.decrypt(envelope, context="credential:c1")

    def test_a_wrong_key_is_a_blocked_error(self) -> None:
        envelope = AesGcmCipher(_StaticProvider()).encrypt(
            "secret", context="resume:r1"
        )

        with pytest.raises(BlockedError):
            AesGcmCipher(_StaticProvider(bytes(32))).decrypt(
                envelope, context="resume:r1"
            )

    def test_a_tampered_ciphertext_is_refused(self) -> None:
        cipher = AesGcmCipher(_StaticProvider())
        envelope = cipher.encrypt("secret", context="resume:r1")
        version, nonce, blob = envelope.split(".")
        flipped = ("A" if blob[0] != "A" else "B") + blob[1:]

        with pytest.raises(BlockedError):
            cipher.decrypt(f"{version}.{nonce}.{flipped}", context="resume:r1")

    def test_a_malformed_envelope_is_refused(self) -> None:
        cipher = AesGcmCipher(_StaticProvider())

        for bad in ("", "v1.only-two", "v2.a.b", "nonsense"):
            with pytest.raises(PermanentError):
                cipher.decrypt(bad, context="resume:r1")

    def test_bad_base64_in_the_envelope_is_refused(self) -> None:
        cipher = AesGcmCipher(_StaticProvider())

        with pytest.raises(PermanentError):
            cipher.decrypt("v1.!!!not-base64!!!.also-bad", context="resume:r1")

    def test_the_key_version_is_reported(self) -> None:
        assert AesGcmCipher(_StaticProvider()).key_version == 1


class TestBuildCipher:
    _llm: ClassVar[dict[str, Any]] = {
        "models": {
            "extraction": "t",
            "classification": "t",
            "embeddings": "t",
            "job_matching": "t",
            "answer_generation": "t",
            "validation": "t",
            "tailoring": "t",
        }
    }

    def _settings(self, **overrides: Any) -> Settings:
        base: dict[str, Any] = {
            "environment": "test",
            "security": {"master_key": KEY_B64},
            "llm": self._llm,
        }
        base.update(overrides)
        return Settings(_env_file=None, **base)  # type: ignore[arg-type]

    def test_a_configured_key_wins(self) -> None:
        cipher = build_cipher(self._settings())

        assert isinstance(cipher._provider, EnvMasterKeyProvider)

    def test_local_without_a_key_falls_back_to_the_keychain(self) -> None:
        cipher = build_cipher(self._settings(environment="local", security={}))

        assert isinstance(cipher._provider, KeyringMasterKeyProvider)

    def test_ci_refuses_to_start_without_a_key(self) -> None:
        """CI must never run on a generated key.

        The refusal is in `Settings` validation, so it fires before any cipher is
        built and before a test could accidentally persist a real document under
        a key that changes on every machine.
        """
        with pytest.raises(ValueError, match="APP_SECURITY__MASTER_KEY"):
            Settings(_env_file=None, environment="ci", security={}, llm=self._llm)  # type: ignore[arg-type]

    def test_production_defers_the_refusal_to_build_cipher(self) -> None:
        """`production` builds a settings object with no key and is stopped by
        `build_cipher` instead. Either layer refusing is fine; the point is that
        a deployment cannot come up on a generated key."""
        settings = Settings(
            _env_file=None, environment="production", security={}, llm=self._llm
        )  # type: ignore[arg-type]

        assert settings.security.master_key == ""
        with pytest.raises(ConfigurationError, match="APP_SECURITY__MASTER_KEY"):
            build_cipher(settings)

    def test_test_environment_gets_a_hermetic_placeholder_key(self) -> None:
        """Tests are reproducible by construction: the placeholder is fixed, so
        a document written by one test run is readable by the next."""
        settings = Settings(
            _env_file=None, environment="test", security={}, llm=self._llm
        )  # type: ignore[arg-type]

        assert settings.security.master_key == "test-only-master-key-not-a-secret"

    def test_build_cipher_also_refuses_outside_local_without_a_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`build_cipher` keeps its own guard for a settings object that reached
        it with no key, rather than trusting the caller to have validated.

        The key is cleared here too, not only in the environment fixture: an
        import of `litellm` inside some other test calls `load_dotenv()` and
        writes this developer's `.env` — which really does carry
        `APP_SECURITY__MASTER_KEY` — into `os.environ` mid-suite, after that
        fixture has already run. `build_cipher` consults the environment, so
        without this the guard quietly stops raising depending on test order.
        """
        monkeypatch.delenv("APP_SECURITY__MASTER_KEY", raising=False)
        settings = self._settings()
        object.__setattr__(settings.security, "master_key", "")
        object.__setattr__(settings, "environment", "production")

        with pytest.raises(ConfigurationError, match="APP_SECURITY__MASTER_KEY"):
            build_cipher(settings)


class TestKeyDerivation:
    def test_the_same_passphrase_and_salt_derive_the_same_key(self) -> None:
        first = derive_key("hunter2", salt=b"salty")
        second = derive_key("hunter2", salt=b"salty")

        assert first == second
        assert len(first) == 32

    def test_a_different_salt_derives_a_different_key(self) -> None:
        assert derive_key("hunter2", salt=b"salty") != derive_key(
            "hunter2", salt=b"pepper"
        )

    def test_a_different_passphrase_derives_a_different_key(self) -> None:
        assert derive_key("hunter2", salt=b"salty") != derive_key(
            "hunter3", salt=b"salty"
        )


class TestFingerprint:
    def test_the_hash_is_stable(self) -> None:
        """Dedup depends on this: the same CV must hash identically across runs."""
        assert fingerprint("same text") == fingerprint("same text")

    def test_different_text_hashes_differently(self) -> None:
        assert fingerprint("a") != fingerprint("b")

    def test_the_hash_is_a_sha256_hex_digest(self) -> None:
        digest = fingerprint("anything")

        assert len(digest) == 64
        assert all(character in "0123456789abcdef" for character in digest)
