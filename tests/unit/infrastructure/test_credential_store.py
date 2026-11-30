"""Unit tests for the encrypted credential store.

The store is the one place a vendor password is held, so the tests use the
real AES-256-GCM cipher and assert the refusals: a blank secret is never
stored, a reference that does not name an account is rejected, and an
envelope moved to another account does not decrypt.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.domain.common.errors import BlockedError, PermanentError
from app.domain.common.ids import CandidateId
from app.infrastructure.credentials.store import (
    CREDENTIAL_CONTEXT_PREFIX,
    CredentialEnvelope,
    CredentialEnvelopeStore,
    EncryptedCredentialStore,
    InMemoryCredentialEnvelopeStore,
    credential_context,
    describe,
    host_of,
)
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("cand-1")
KEY = "aW50ZXJydXB0cy1zdWl0ZS1tYXN0ZXIta2V5LTMyYnk="


@pytest.fixture
def envelopes() -> InMemoryCredentialEnvelopeStore:
    return InMemoryCredentialEnvelopeStore()


@pytest.fixture
def store(envelopes: InMemoryCredentialEnvelopeStore) -> EncryptedCredentialStore:
    return EncryptedCredentialStore(
        cipher=AesGcmCipher(EnvMasterKeyProvider(KEY)), envelopes=envelopes
    )


def test_context_binds_candidate_host_and_username() -> None:
    context = credential_context(candidate_id=CANDIDATE, host="a.example", username="ada")
    assert context == f"{CREDENTIAL_CONTEXT_PREFIX}:cand-1:a.example:ada"


@pytest.mark.parametrize(
    ("raw", "host"),
    [
        ("HTTPS://Example.com:443/apply", "example.com"),
        ("https://example.com/login", "example.com"),
        ("Example.COM", "example.com"),
        ("", ""),
    ],
)
def test_host_of_normalises_case_scheme_and_port(raw: str, host: str) -> None:
    assert host_of(raw) == host


async def test_store_round_trips_a_secret_and_never_keeps_plaintext(
    store: EncryptedCredentialStore, envelopes: InMemoryCredentialEnvelopeStore
) -> None:
    reference = await store.store(
        candidate_id=CANDIDATE,
        url_or_host="https://Jobs.Example.com:8443/login",
        username="ada",
        secret="s3cret-pw",
    )
    assert reference == "cand-1:jobs.example.com:ada"
    row = await envelopes.find(candidate_id=CANDIDATE, host="jobs.example.com", username="ada")
    assert row is not None
    assert "s3cret-pw" not in row.secret_envelope
    assert await store.get(reference) == "s3cret-pw"
    assert envelopes.used == [reference]


async def test_two_urls_for_one_vendor_are_one_credential(
    store: EncryptedCredentialStore, envelopes: InMemoryCredentialEnvelopeStore
) -> None:
    first = await store.store(
        candidate_id=CANDIDATE, url_or_host="https://x.example/a", username="u", secret="one"
    )
    second = await store.store(
        candidate_id=CANDIDATE, url_or_host="X.example", username="u", secret="two"
    )
    assert first == second
    assert await store.get(first) == "two"


@pytest.mark.parametrize(
    ("url", "username", "secret", "message"),
    [
        ("", "ada", "pw", "needs a host"),
        ("x.example", "   ", "pw", "needs a username"),
        ("x.example", "ada", "", "cannot be empty"),
    ],
)
async def test_store_refuses_incomplete_credentials(
    store: EncryptedCredentialStore,
    envelopes: InMemoryCredentialEnvelopeStore,
    url: str,
    username: str,
    secret: str,
    message: str,
) -> None:
    with pytest.raises(PermanentError, match=message):
        await store.store(candidate_id=CANDIDATE, url_or_host=url, username=username, secret=secret)
    assert await envelopes.find(candidate_id=CANDIDATE, host="x.example", username="ada") is None


@pytest.mark.parametrize("bad", ["", "only-one", "a:b", "a:b:c:d"])
async def test_get_rejects_a_reference_that_is_not_three_segments(
    store: EncryptedCredentialStore, bad: str
) -> None:
    with pytest.raises(PermanentError, match="must name its candidate"):
        await store.get(bad)


async def test_get_of_an_unknown_reference_is_a_permanent_error(
    store: EncryptedCredentialStore, envelopes: InMemoryCredentialEnvelopeStore
) -> None:
    with pytest.raises(PermanentError, match="no credential is stored"):
        await store.get("cand-1:x.example:ada")
    assert envelopes.used == []


async def test_exists_and_reference_reveal_only_presence(
    store: EncryptedCredentialStore,
) -> None:
    assert not await store.exists(candidate_id=CANDIDATE, host="x.example", username="ada")
    assert await store.reference(candidate_id=CANDIDATE, host="x.example", username="ada") is None
    await store.store(candidate_id=CANDIDATE, url_or_host="x.example", username="ada", secret="pw")
    assert await store.exists(candidate_id=CANDIDATE, host="X.EXAMPLE", username="ada")
    assert (
        await store.reference(candidate_id=CANDIDATE, host="X.EXAMPLE", username="ada")
        == "cand-1:x.example:ada"
    )
    assert not await store.exists(
        candidate_id=CandidateId("other"), host="x.example", username="ada"
    )


async def test_an_envelope_bound_to_another_account_is_blocked(
    store: EncryptedCredentialStore, envelopes: InMemoryCredentialEnvelopeStore
) -> None:
    reference = await store.store(
        candidate_id=CANDIDATE, url_or_host="x.example", username="ada", secret="pw"
    )
    row = await envelopes.find(candidate_id=CANDIDATE, host="x.example", username="ada")
    assert row is not None
    await envelopes.put(replace(row, encryption_context="credential:other:x.example:ada"))
    with pytest.raises(BlockedError) as caught:
        await store.get(reference)
    assert caught.value.rule == "credential_context_mismatch"


async def test_a_row_copied_to_another_username_does_not_decrypt(
    store: EncryptedCredentialStore, envelopes: InMemoryCredentialEnvelopeStore
) -> None:
    await store.store(candidate_id=CANDIDATE, url_or_host="x.example", username="ada", secret="pw")
    row = await envelopes.find(candidate_id=CANDIDATE, host="x.example", username="ada")
    assert row is not None
    forged = replace(row, username="eve", encryption_context="")
    forged = replace(
        forged,
        encryption_context=credential_context(
            candidate_id=CANDIDATE, host="x.example", username="eve"
        ),
    )
    await envelopes.put(forged)
    with pytest.raises(BlockedError):
        await store.get(forged.reference)


def test_describe_lists_only_fields_safe_to_log() -> None:
    envelope = CredentialEnvelope(
        candidate_id=CANDIDATE,
        host="x.example",
        username="ada",
        secret_envelope="v1.nonce.ciphertext",
        encryption_context="credential:cand-1:x.example:ada",
    )
    shown = describe(envelope)
    assert set(shown) == {"host", "username", "key_version", "context"}
    assert "ciphertext" not in str(shown)


def test_in_memory_store_satisfies_the_envelope_protocol(
    envelopes: InMemoryCredentialEnvelopeStore,
) -> None:
    assert isinstance(envelopes, CredentialEnvelopeStore)
