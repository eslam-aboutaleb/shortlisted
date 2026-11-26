"""Key rotation: an envelope must outlive the key it was written under.

`APP_SECURITY__MASTER_KEY` is a value an operator rotates, and every resume
and credential already stored is sealed with the generation that was active
at the time. Without a read path those envelopes are orphaned: the ciphertext
is still authenticated, still intact, and permanently undecryptable. So what
is pinned here is the rotation contract rather than the happy path the
integration suites already cover:

* an envelope names the key generation it was sealed under, and a provider
  that still holds an earlier generation decrypts it;
* a provider whose history does not reach that generation refuses the read
  with a `BlockedError` - never a wrong plaintext, never an empty string;
* the rotation path changes nothing about the cryptography: AES-256-GCM, a
  fresh `os.urandom` nonce per encryption, the context still bound as AAD, and
  an unauthenticated ciphertext still refused.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from app.config.settings import ConfigurationError, Settings
from app.domain.common.errors import BlockedError, PermanentError
from app.infrastructure.crypto.cipher import (
    AesGcmCipher,
    EnvMasterKeyProvider,
    KeyringMasterKeyProvider,
    MasterKey,
    build_cipher,
)

pytestmark = pytest.mark.unit

#: Two generations of key material. Fixed rather than random so a failure
#: names the generation, not a nonce.
KEY = bytes(range(32))
KEY_B64 = base64.urlsafe_b64encode(KEY).decode().rstrip("=")
ROTATED = bytes(range(1, 33))
ROTATED_B64 = base64.urlsafe_b64encode(ROTATED).decode().rstrip("=")
THIRD = bytes(range(2, 34))
THIRD_B64 = base64.urlsafe_b64encode(THIRD).decode().rstrip("=")


class _FakeKeyring:
    """The OS keychain, as a dict of `(service, account)` to stored value."""

    def __init__(self, accounts: dict[tuple[str, str], str] | None = None) -> None:
        self.accounts = dict(accounts or {})
        self.written: list[tuple[str, str, str]] = []

    def get_password(self, service: str, account: str) -> str | None:
        return self.accounts.get((service, account))

    def set_password(self, service: str, account: str, value: str) -> None:
        self.accounts[(service, account)] = value
        self.written.append((service, account, value))


def _patch_keyring(monkeypatch: pytest.MonkeyPatch, keyring: _FakeKeyring) -> None:
    import keyring as keyring_module

    monkeypatch.setattr(keyring_module, "get_password", keyring.get_password)
    monkeypatch.setattr(keyring_module, "set_password", keyring.set_password)


class TestEnvelopeKeyVersion:
    def test_an_envelope_sealed_on_generation_one_is_unstamped(self) -> None:
        """The original layout survives unchanged: a version-one envelope
        needs no stamp, so envelopes written before rotation still decode."""
        envelope = AesGcmCipher(EnvMasterKeyProvider(KEY_B64)).encrypt(
            "x", context="resume:r1"
        )

        assert envelope.startswith("v1.")
        assert len(envelope.split(".")) == 3

    def test_a_later_generation_is_stamped_into_the_envelope(self) -> None:
        envelope = AesGcmCipher(EnvMasterKeyProvider(THIRD_B64, version=3)).encrypt(
            "x", context="resume:r1"
        )

        version, generation, nonce, blob = envelope.split(".")
        assert version == "v1"
        assert generation == "3"
        assert nonce and blob

    def test_a_malformed_generation_stamp_is_refused(self) -> None:
        cipher = AesGcmCipher(EnvMasterKeyProvider(KEY_B64))

        with pytest.raises(PermanentError):
            cipher.decrypt("v1.not-a-version.nonce.blob", context="resume:r1")

    def test_an_envelope_carries_no_plaintext(self) -> None:
        cipher = AesGcmCipher(EnvMasterKeyProvider(THIRD_B64, version=3))

        plaintext = "Eslam's confidential CV text"
        envelope = cipher.encrypt(plaintext, context="resume:r1")

        # Short words can occur by chance in random base64 ciphertext. Inspect
        # the decoded payload, rather than rejecting random two-letter tokens.
        blob = envelope.rsplit(".", 1)[1]
        payload = base64.urlsafe_b64decode(blob + "=" * (-len(blob) % 4))
        assert plaintext not in envelope
        assert plaintext.encode() not in payload
        assert cipher.decrypt(envelope, context="resume:r1") == plaintext


class TestRotationReadPath:
    def _rotated(self) -> AesGcmCipher:
        """Generation two, with generation one still readable."""
        return AesGcmCipher(
            EnvMasterKeyProvider(ROTATED_B64, version=2, previous_keys={1: KEY_B64})
        )

    def test_an_earlier_generation_decrypts_its_own_envelope(self) -> None:
        legacy = AesGcmCipher(EnvMasterKeyProvider(KEY_B64)).encrypt(
            "Eslam's CV text", context="resume:r1"
        )

        assert self._rotated().decrypt(legacy, context="resume:r1") == "Eslam's CV text"

    def test_a_stamped_envelope_from_a_middle_generation_decrypts(self) -> None:
        middle = AesGcmCipher(EnvMasterKeyProvider(ROTATED_B64, version=2)).encrypt(
            "secret", context="credential:c1"
        )
        third = AesGcmCipher(
            EnvMasterKeyProvider(
                THIRD_B64, version=3, previous_keys={1: KEY_B64, 2: ROTATED_B64}
            )
        )

        assert third.decrypt(middle, context="credential:c1") == "secret"

    def test_the_current_generation_decrypts_new_envelopes(self) -> None:
        cipher = self._rotated()

        envelope = cipher.encrypt("fresh", context="resume:r1")

        assert cipher.decrypt(envelope, context="resume:r1") == "fresh"

    def test_a_generation_the_provider_cannot_resolve_fails_closed(self) -> None:
        """No key, no plaintext: an unknown version is a refusal, not a guess
        at a key that might still work."""
        cipher = self._rotated()
        envelope = AesGcmCipher(EnvMasterKeyProvider(THIRD_B64, version=9)).encrypt(
            "secret", context="resume:r1"
        )

        with pytest.raises(BlockedError) as refused:
            cipher.decrypt(envelope, context="resume:r1")

        assert refused.value.rule == "cipher_unknown_key_version"
        assert refused.value.details["key_version"] == 9

    def test_a_provider_without_a_history_refuses_an_older_envelope(self) -> None:
        """A single-key provider can only read what it just wrote. Rotating
        the old key away orphans the envelope, and that is a loud refusal
        rather than a silent wrong answer."""
        cipher = AesGcmCipher(EnvMasterKeyProvider(ROTATED_B64, version=2))
        legacy = AesGcmCipher(EnvMasterKeyProvider(KEY_B64)).encrypt(
            "secret", context="resume:r1"
        )

        with pytest.raises(BlockedError) as refused:
            cipher.decrypt(legacy, context="resume:r1")

        assert refused.value.rule == "cipher_unknown_key_version"

    def test_a_tampered_ciphertext_is_still_refused_after_rotation(self) -> None:
        cipher = self._rotated()
        envelope = cipher.encrypt("secret", context="resume:r1")
        parts = envelope.split(".")
        parts[-1] = ("A" if parts[-1][0] != "A" else "B") + parts[-1][1:]

        with pytest.raises(BlockedError):
            cipher.decrypt(".".join(parts), context="resume:r1")

    def test_the_context_still_binds_a_rotated_envelope(self) -> None:
        cipher = self._rotated()
        envelope = cipher.encrypt("secret", context="resume:r1")

        with pytest.raises(BlockedError):
            cipher.decrypt(envelope, context="credential:c1")

    def test_two_encryptions_on_a_later_generation_still_differ(self) -> None:
        """A fresh nonce per encryption survives rotation unchanged."""
        cipher = self._rotated()

        assert cipher.encrypt("same", context="resume:r1") != cipher.encrypt(
            "same", context="resume:r1"
        )


class TestKeyringRotation:
    def test_a_previous_generation_is_read_from_its_own_account(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A keyring that kept the old key under its generation account can
        still read what it sealed.

        This is the rotation itself: the key that was at `master-key` while
        generation one was active moves to `master-key-v1`, and the new
        generation takes the active account.
        """
        keyring = _FakeKeyring({("job-agent", "master-key"): KEY_B64})
        _patch_keyring(monkeypatch, keyring)
        legacy = AesGcmCipher(KeyringMasterKeyProvider("job-agent")).encrypt(
            "Eslam's CV text", context="resume:r1"
        )
        assert keyring.written == [], "the key already in the keychain is reused"

        keyring.accounts[("job-agent", "master-key")] = ROTATED_B64
        keyring.accounts[("job-agent", "master-key-v1")] = KEY_B64
        cipher = AesGcmCipher(KeyringMasterKeyProvider("job-agent", version=2))

        assert cipher.decrypt(legacy, context="resume:r1") == "Eslam's CV text"

    def test_a_missing_generation_account_never_generates_a_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A read must not mint a key: a key the envelope was not sealed with
        would fail authentication anyway, and the keyring would be polluted."""
        keyring = _FakeKeyring({("job-agent", "master-key"): ROTATED_B64})
        _patch_keyring(monkeypatch, keyring)

        cipher = AesGcmCipher(KeyringMasterKeyProvider("job-agent", version=2))
        envelope = AesGcmCipher(EnvMasterKeyProvider(THIRD_B64, version=3)).encrypt(
            "secret", context="resume:r1"
        )

        with pytest.raises(BlockedError) as refused:
            cipher.decrypt(envelope, context="resume:r1")

        assert refused.value.rule == "cipher_unknown_key_version"
        assert keyring.written == []

    def test_an_unavailable_keychain_fails_closed_on_a_previous_generation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import keyring as keyring_module

        def explode(*_args: Any) -> str:
            raise RuntimeError("keychain locked")

        monkeypatch.setattr(keyring_module, "get_password", explode)

        with pytest.raises(ConfigurationError, match="keychain"):
            KeyringMasterKeyProvider("job-agent", version=2).get_key_for_version(1)

    def test_the_active_generation_is_the_one_the_keyring_holds(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        keyring = _FakeKeyring({("job-agent", "master-key"): ROTATED_B64})
        _patch_keyring(monkeypatch, keyring)

        assert (
            KeyringMasterKeyProvider("job-agent", version=4).get_key().key_version == 4
        )


class TestRotationConfiguration:
    def _settings(self, **overrides: Any) -> Settings:
        base: dict[str, Any] = {
            "environment": "test",
            "security": {"master_key": ROTATED_B64},
        }
        base.update(overrides)
        return Settings(**base)

    def test_a_rotated_key_keeps_the_previous_generation_readable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APP_SECURITY__MASTER_KEY_VERSION", "2")
        monkeypatch.setenv(
            "APP_SECURITY__MASTER_KEY_HISTORY", json.dumps({"1": KEY_B64})
        )
        legacy = AesGcmCipher(EnvMasterKeyProvider(KEY_B64)).encrypt(
            "Eslam's CV text", context="resume:r1"
        )

        cipher = build_cipher(self._settings())

        assert cipher.decrypt(legacy, context="resume:r1") == "Eslam's CV text"
        assert cipher.encrypt("new", context="resume:r1").split(".")[1] == "2"

    def test_no_rotation_configured_means_one_key_on_generation_one(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("APP_SECURITY__MASTER_KEY_VERSION", raising=False)
        monkeypatch.delenv("APP_SECURITY__MASTER_KEY_HISTORY", raising=False)

        cipher = build_cipher(self._settings())

        assert cipher.key_version == 1
        assert len(cipher.encrypt("x", context="resume:r1").split(".")) == 3

    def test_a_history_that_is_not_a_json_object_is_a_named_configuration_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APP_SECURITY__MASTER_KEY_HISTORY", "not-json")

        with pytest.raises(ConfigurationError, match="MASTER_KEY_HISTORY"):
            build_cipher(self._settings())

    def test_a_history_that_is_not_a_mapping_is_a_named_configuration_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APP_SECURITY__MASTER_KEY_HISTORY", json.dumps([KEY_B64]))

        with pytest.raises(ConfigurationError, match="MASTER_KEY_HISTORY"):
            build_cipher(self._settings())

    def test_a_version_that_is_not_an_integer_is_a_named_configuration_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APP_SECURITY__MASTER_KEY_VERSION", "second")

        with pytest.raises(ConfigurationError, match="MASTER_KEY_VERSION"):
            build_cipher(self._settings())

    def test_a_history_entry_that_is_not_a_key_is_a_named_configuration_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APP_SECURITY__MASTER_KEY_VERSION", "2")
        monkeypatch.setenv(
            "APP_SECURITY__MASTER_KEY_HISTORY", json.dumps({"1": "not-base64!!"})
        )
        cipher = build_cipher(self._settings())
        legacy = AesGcmCipher(EnvMasterKeyProvider(KEY_B64)).encrypt(
            "secret", context="resume:r1"
        )

        with pytest.raises(ConfigurationError, match="key version 1"):
            cipher.decrypt(legacy, context="resume:r1")


class TestMasterKeyIntegrity:
    def test_previous_key_material_is_validated_on_first_use(self) -> None:
        provider = EnvMasterKeyProvider(
            ROTATED_B64, version=2, previous_keys={1: "not-base64!!"}
        )

        with pytest.raises(ConfigurationError, match="key version 1"):
            provider.get_key_for_version(1)

    def test_the_source_and_version_are_recorded_per_key(self) -> None:
        provider = EnvMasterKeyProvider(
            ROTATED_B64, version=7, previous_keys={5: KEY_B64}
        )

        assert provider.get_key() == MasterKey(
            key=ROTATED, key_version=7, source="environment"
        )
        assert provider.get_key_for_version(5) == MasterKey(
            key=KEY, key_version=5, source="environment"
        )
        assert provider.get_key_for_version(4) is None


class TestMasterKeyConfigurationErrors:
    """A bad key must name the variable the operator has to fix.

    The active key lives in `APP_SECURITY__MASTER_KEY`; blaming the version
    variable sends the operator to correct a setting that was never wrong.
    """

    def test_an_undecodable_master_key_names_the_master_key_variable(self) -> None:
        provider = EnvMasterKeyProvider("not-base64!!")

        with pytest.raises(ConfigurationError) as caught:
            provider.get_key()

        assert "APP_SECURITY__MASTER_KEY" in str(caught.value)
        assert "MASTER_KEY_VERSION" not in str(caught.value)

    def test_a_wrong_length_master_key_names_the_master_key_variable(self) -> None:
        # The 35-byte value ci.yml shipped before this regression test.
        provider = EnvMasterKeyProvider(
            "dGVzdC1vbmx5LW1hc3Rlci1rZXktbm90LWEtc2VjcmV0ISE="
        )

        with pytest.raises(ConfigurationError) as caught:
            provider.get_key()

        assert "APP_SECURITY__MASTER_KEY" in str(caught.value)
        assert "35" in str(caught.value)
        assert "MASTER_KEY_VERSION" not in str(caught.value)


class TestCheckedInTestKeys:
    """Every checked-in `APP_SECURITY__MASTER_KEY` must decode to 32 bytes.

    These values are documentation by example: a wrong-length one fails every
    encrypted write with a 500 the first time a real flow touches the cipher,
    which is how the 35-byte CI key was found.
    """

    def test_workflow_and_compose_keys_decode_to_32_bytes(self) -> None:
        root = Path(__file__).resolve().parents[4]
        files = [
            root / ".github" / "workflows" / "ci.yml",
            root / ".github" / "workflows" / "llm-evals.yml",
            root / "docker-compose.acceptance.yml",
        ]
        for path in files:
            for line in path.read_text().splitlines():
                stripped = line.strip()
                if not stripped.startswith("APP_SECURITY__MASTER_KEY:"):
                    continue
                value = stripped.split(":", 1)[1].strip().strip('"').strip("'")
                if not value or value.startswith("${"):
                    continue
                decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
                assert len(decoded) == 32, (
                    f"{path.name} APP_SECURITY__MASTER_KEY decodes to {len(decoded)} bytes, not 32"
                )
