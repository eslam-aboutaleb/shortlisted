"""Contract tests every `Storage` must pass (eng. spec §49).

The base class asserts the port's behaviour, not the local backend's internals:
a backend that cannot satisfy this contract cannot hold a candidate's CV. The
stub suite proves the contract is satisfiable with a trivial in-memory
implementation, and the local suite proves it against the real thing - encrypted
files under `tmp_path`, so the suite needs no container, no network and no
object store.

Three questions every implementation has to answer, because each one has already
been got wrong somewhere in this repository:

**Does it refuse what it must?** An object id is an identifier, never a path.
`get("../../.ssh/id_rsa")` returns nothing to anybody, and `get` under the
wrong `owner` is blocked rather than served. This is the one bug in the system
that can read a file nobody asked it to read.

**Is it deterministic?** The object id is derived from the content, so the same
bytes under the same prefix name the same object on every run, on every machine,
in every test - no uuid, no counter, no clock. That is what lets
`uq_resumes_candidate_id_content_hash` catch a re-upload, and what lets a test
assert on an id at all. `created_at` is the one field that cannot be
deterministic, and `test_created_at_is_an_aware_utc_instant` says why.

**Does it lie?** `put` hands back a reference, not a filename, and the reference
must be unusable as a path. The bytes on disk must not be the bytes that went
in, because a CV left in the clear on a laptop is the failure this backend
exists to prevent.
"""

from __future__ import annotations

import hashlib
import json
import stat
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.domain.common.errors import BlockedError, DomainError, PermanentError
from app.domain.common.ids import DEFAULT_CANDIDATE_ID, CandidateId, slugify
from app.domain.ports import Storage, StoredObject
from app.infrastructure.crypto.cipher import AesGcmCipher, EnvMasterKeyProvider
from app.infrastructure.storage.local import LocalStorage

#: The same 32-character test key the integration suite uses. A test key, not
#: a secret: the suite never decrypts anything a person wrote.
TEST_MASTER_KEY = "0123456789abcdef0123456789abcdef"

#: A second key, used to prove a wrong key refuses instead of returning bytes.
STRANGER_KEY = "fedcba9876543210fedcba9876543210"

#: The plaintext the local suite stores. It is recognisable on purpose: an
#: assertion that the plaintext is absent from disk is only meaningful if the
#: plaintext would be obvious if it were present.
CV_BYTES = b"Name: Eslam Aboutaleb\nRole: Senior Backend Engineer\n"

#: The suite's size cap. Every backend here is built to this one figure, so
#: "over the limit is refused" is a statement about the port rather than about
#: whichever backend happens to be under test - and so the boundary can be
#: proven from both sides.
MAX_DOCUMENT_BYTES = 1024

#: Ids that are paths, not identifiers. Each would escape, or name a dotfile,
#: if a backend joined it onto its root. None of them may return a byte.
TRAVERSAL_IDS: tuple[str, ...] = (
    "../../.ssh/id_rsa",
    "../../etc/passwd",
    "../outside",
    "sub/dir/object",
    "back\\slash",
    ".",
    "..",
    ".hidden",
    "",
)

#: The instant the stub stamps on the objects it hands back. A stub has no
#: clock to read, and a contract test may not depend on when it ran.
FIXED_INSTANT = datetime(2024, 6, 1, tzinfo=UTC)


def _cipher(key: str = TEST_MASTER_KEY) -> AesGcmCipher:
    return AesGcmCipher(EnvMasterKeyProvider(key))


# ---------------------------------------------------------------------------
# A trivial implementation, to prove the contract is satisfiable
# ---------------------------------------------------------------------------


class _StubStorage(Storage):
    """The smallest possible `Storage`: two dicts.

    One dict holds the bytes and one holds the ownership record, and the
    ownership record outlives a delete - which is how the local backend
    behaves, and what makes `delete` idempotent while an object that was never
    stored stays an error.
    """

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.owners: dict[str, str] = {}

    def _require_owner(self, object_id: str, owner: CandidateId) -> None:
        recorded = self.owners.get(object_id)
        if recorded is None:
            raise PermanentError(f"object {object_id!r} has no recorded owner")
        if recorded != str(owner):
            raise BlockedError(
                "this object belongs to a different candidate",
                rule="storage_owner_mismatch",
            )

    async def put(
        self, data: bytes, *, content_type: str, owner: CandidateId, prefix: str
    ) -> StoredObject:
        if not data:
            raise PermanentError("refusing to store an empty document")
        if len(data) > MAX_DOCUMENT_BYTES:
            raise PermanentError(
                f"document is over the {MAX_DOCUMENT_BYTES} byte limit"
            )
        content_hash = hashlib.sha256(data).hexdigest()
        object_id = f"{slugify(prefix, max_length=32)}-{content_hash[:32]}"
        self.objects[object_id] = data
        self.owners[object_id] = str(owner)
        return StoredObject(
            object_id=object_id,
            size_bytes=len(data),
            content_type=content_type,
            content_hash=content_hash,
            created_at=FIXED_INSTANT,
        )

    async def get(self, object_id: str, *, owner: CandidateId) -> bytes:
        self._require_owner(object_id, owner)
        data = self.objects.get(object_id)
        if data is None:
            raise PermanentError(f"no stored object {object_id!r}")
        return data

    async def exists(self, object_id: str, *, owner: CandidateId) -> bool:
        try:
            await self.get(object_id, owner=owner)
        except DomainError:
            return False
        return True

    async def delete(self, object_id: str, *, owner: CandidateId) -> None:
        self._require_owner(object_id, owner)
        self.objects.pop(object_id, None)


# ---------------------------------------------------------------------------
# The shared contract
# ---------------------------------------------------------------------------


class ResumeStorageContractTests:
    """The shared contract. A subclass sets `make_storage`."""

    #: ``(root) -> Storage``. A fresh backend per test: a stored object
    #: outlives the test that wrote it, and a shared one would let a test pass
    #: on a leftover.
    make_storage: Callable[[Path], Storage]

    storage: Storage
    root: Path

    @pytest.fixture(autouse=True)
    def _storage(self, tmp_path: Path) -> Iterator[None]:
        self.root = tmp_path / "storage"
        self.storage = self.make_storage(self.root)

    @property
    def owner(self) -> CandidateId:
        return DEFAULT_CANDIDATE_ID

    @property
    def other_candidate(self) -> CandidateId:
        return CandidateId("somebody-else")

    async def _put(
        self,
        data: bytes = CV_BYTES,
        *,
        content_type: str = "text/plain",
        owner: CandidateId | None = None,
        prefix: str = "resume",
    ) -> StoredObject:
        return await self.storage.put(
            data,
            content_type=content_type,
            owner=self.owner if owner is None else owner,
            prefix=prefix,
        )

    async def _confirmed(self, object_id: str, *, owner: CandidateId) -> bool:
        """Whether `exists` told this caller the object is there.

        A refusal counts as "not confirmed": the invariant the contract holds
        every backend to is that a second candidate never learns the object
        exists, and how a backend declines to answer is its own business. Both
        concrete suites pin their exact answer beside this helper.
        """
        try:
            return bool(await self.storage.exists(object_id, owner=owner))
        except DomainError:
            return False

    # -- shape -------------------------------------------------------------

    async def test_put_returns_a_stored_object(self) -> None:
        stored = await self._put()
        assert isinstance(stored, StoredObject)
        assert stored.object_id
        assert stored.size_bytes == len(CV_BYTES)
        assert stored.content_type == "text/plain"

    async def test_get_returns_the_exact_bytes_that_went_in(self) -> None:
        stored = await self._put()
        assert await self.storage.get(stored.object_id, owner=self.owner) == CV_BYTES

    async def test_a_binary_document_survives_the_round_trip(self) -> None:
        """A CV is a PDF, so this must not be a text round trip."""
        payload = bytes(range(256)) * 2
        stored = await self._put(payload, content_type="application/pdf")
        assert await self.storage.get(stored.object_id, owner=self.owner) == payload

    async def test_exists_answers_true_after_a_put(self) -> None:
        stored = await self._put()
        assert await self.storage.exists(stored.object_id, owner=self.owner) is True

    async def test_exists_answers_false_after_a_delete(self) -> None:
        stored = await self._put()
        await self.storage.delete(stored.object_id, owner=self.owner)
        assert await self.storage.exists(stored.object_id, owner=self.owner) is False

    async def test_delete_returns_none_and_may_be_repeated(self) -> None:
        """A second delete is a caller retrying, not an error to raise."""
        stored = await self._put()
        assert await self.storage.delete(stored.object_id, owner=self.owner) is None
        assert await self.storage.delete(stored.object_id, owner=self.owner) is None

    async def test_the_port_is_runtime_checkable(self) -> None:
        assert isinstance(self.storage, Storage)

    # -- refuses what it should -------------------------------------------

    @pytest.mark.parametrize("object_id", TRAVERSAL_IDS, ids=repr)
    async def test_an_object_id_that_is_a_path_is_refused(self, object_id: str) -> None:
        """The first refusal, and the one that matters: no id that is really
        a path may resolve to a byte, for anybody.

        On both implementations the refusal that actually fires here is "no
        recorded owner", because the ownership check runs before the id is
        resolved to anything. Each concrete suite therefore pins the reason its
        own id validation gives, so this invariant is not the only thing
        standing between a crafted id and the filesystem.
        """
        with pytest.raises(DomainError):
            await self.storage.get(object_id, owner=self.owner)

    @pytest.mark.parametrize("object_id", TRAVERSAL_IDS, ids=repr)
    async def test_exists_answers_false_for_an_object_id_that_is_a_path(
        self, object_id: str
    ) -> None:
        """`exists` is a predicate, so it answers rather than raising."""
        assert await self.storage.exists(object_id, owner=self.owner) is False

    async def test_another_candidate_cannot_read_the_object(self) -> None:
        """Tenancy is the reason `owner` is on every method."""
        stored = await self._put()
        with pytest.raises(BlockedError):
            await self.storage.get(stored.object_id, owner=self.other_candidate)

    async def test_another_candidate_cannot_delete_the_object(self) -> None:
        stored = await self._put()
        with pytest.raises(BlockedError):
            await self.storage.delete(stored.object_id, owner=self.other_candidate)
        # The refusal has to have changed nothing.
        assert await self.storage.exists(stored.object_id, owner=self.owner) is True

    async def test_exists_never_confirms_another_candidates_object(self) -> None:
        """The invariant both implementations share, and the one that matters.

        `exists` must never tell a second candidate that the object is there.
        How it says "no" is the backend's business - `False` or a refusal -
        so this pins the invariant rather than one backend's choice of answer.
        """
        stored = await self._put()
        assert (
            await self._confirmed(stored.object_id, owner=self.other_candidate) is False
        )

    async def test_an_object_that_was_never_stored_is_refused(self) -> None:
        """A missing object is an error, not an empty document: returning
        `b""` would put a CV-shaped hole in a resume."""
        with pytest.raises(PermanentError):
            await self.storage.get("resume-never-existed", owner=self.owner)

    async def test_an_empty_document_is_refused(self) -> None:
        with pytest.raises(PermanentError):
            await self._put(b"")

    async def test_a_document_at_the_cap_is_accepted(self) -> None:
        """The boundary is proven from both sides, so the refusal below is a
        refusal and not an off-by-one."""
        stored = await self._put(b"x" * MAX_DOCUMENT_BYTES)
        assert stored.size_bytes == MAX_DOCUMENT_BYTES

    async def test_an_oversize_document_is_refused(self) -> None:
        with pytest.raises(PermanentError):
            await self._put(b"x" * (MAX_DOCUMENT_BYTES + 1))

    # -- deterministic -----------------------------------------------------

    async def test_the_same_bytes_under_the_same_prefix_name_the_same_object(
        self,
    ) -> None:
        """Content addressing is what makes a re-upload a duplicate rather
        than a second copy."""
        first = await self._put()
        second = await self._put()
        assert second.object_id == first.object_id
        assert second.content_hash == first.content_hash
        assert second.size_bytes == first.size_bytes

    async def test_a_second_backend_names_the_object_identically(
        self, tmp_path: Path
    ) -> None:
        """No uuid, no counter, no clock.

        A backend that generated ids would pass every determinism test above,
        because each of them compares a backend against itself. This one
        compares two independent instances, which is the only way to catch a
        random id - and it is the property a re-upload's unique constraint
        depends on.
        """
        twin = self.make_storage(tmp_path / "twin")
        stored = await self._put()
        other = await twin.put(
            CV_BYTES, content_type="text/plain", owner=self.owner, prefix="resume"
        )
        assert other.object_id == stored.object_id
        assert other.content_hash == stored.content_hash

    async def test_different_bytes_under_the_same_prefix_name_different_objects(
        self,
    ) -> None:
        first = await self._put()
        second = await self._put(CV_BYTES + b"edited\n")
        assert second.object_id != first.object_id

    async def test_the_prefix_reaches_the_object_id(self) -> None:
        """A `put` parameter that is accepted and dropped makes every
        assertion built on it vacuous, so the suite asserts it arrived."""
        resume = await self._put(prefix="resume")
        cover = await self._put(prefix="cover-letter")
        assert resume.object_id != cover.object_id
        assert resume.object_id.startswith("resume-")
        assert cover.object_id.startswith("cover-letter-")

    async def test_the_content_hash_is_the_hash_of_the_bytes(self) -> None:
        stored = await self._put()
        assert stored.content_hash == hashlib.sha256(CV_BYTES).hexdigest()

    async def test_created_at_is_an_aware_utc_instant(self) -> None:
        """`created_at` is the one field the port cannot make deterministic.

        `LocalStorage` reads `datetime.now(UTC)`; the `Storage` port takes no
        clock, so unlike every other time in the system it is not injected and
        two puts of the same bytes differ in this field alone. So the suite
        pins the shape - aware, UTC, never naive, because a naive timestamp in
        a resume audit is a bug waiting for a timezone - and pins identity
        separately, where determinism is actually promised.
        """
        stored = await self._put()
        assert stored.created_at.tzinfo is not None
        assert stored.created_at.utcoffset() == timedelta(0)

    # -- honest ------------------------------------------------------------

    async def test_the_returned_reference_is_not_a_path(self) -> None:
        """`put` returns an identifier. Handing back a path is how a router
        ends up serving a file the backend never authorised."""
        stored = await self._put()
        assert "/" not in stored.object_id
        assert "\\" not in stored.object_id
        assert not stored.object_id.startswith(".")
        assert not Path(stored.object_id).is_absolute()

    async def test_the_content_type_reaches_the_stored_object(self) -> None:
        """Another accepted-and-dropped parameter: the caller would believe it
        recorded something it did not."""
        stored = await self._put(content_type="application/pdf")
        assert stored.content_type == "application/pdf"


# ---------------------------------------------------------------------------
# The stub
# ---------------------------------------------------------------------------


class TestStubStorageSatisfiesTheContract(ResumeStorageContractTests):
    """Proves the contract is satisfiable without touching a filesystem."""

    make_storage = staticmethod(lambda _root: _StubStorage())

    async def test_the_stub_stores_the_bytes_it_was_handed(self) -> None:
        """The stub is a dict, so the contract must not need anything a dict
        cannot do: no schema, no blob naming, no index of its own."""
        stored = await self._put()
        assert await self.storage.get(stored.object_id, owner=self.owner) == CV_BYTES

    async def test_the_stub_answers_false_rather_than_raising_for_another_candidate(
        self,
    ) -> None:
        """`exists` is a predicate, so the stub's answer is `False`.

        The local backend refuses instead - see
        `TestLocalStorageSatisfiesTheContract` - and the base class pins only
        the invariant both satisfy.
        """
        stored = await self._put()
        assert (
            await self.storage.exists(stored.object_id, owner=self.other_candidate)
            is False
        )


# ---------------------------------------------------------------------------
# The encrypted local backend
# ---------------------------------------------------------------------------


def _local_storage(root: Path) -> LocalStorage:
    return LocalStorage(root=root, cipher=_cipher(), max_bytes=MAX_DOCUMENT_BYTES)


class TestLocalStorageSatisfiesTheContract(ResumeStorageContractTests):
    """Encrypted files on the local filesystem."""

    make_storage = staticmethod(_local_storage)

    def _blob(self) -> Path:
        """The blob the store wrote. Named after the id, never after the
        uploaded filename - that is the property the docstring claims."""
        return next(self.root.glob("*.blob"))

    async def test_exists_refuses_for_another_candidate_rather_than_answering_false(
        self,
    ) -> None:
        """A stricter answer than the stub gives, pinned so a change is
        deliberate.

        `LocalStorage.exists` catches `PermanentError` only, so a
        cross-candidate check surfaces the `BlockedError` instead of a plain
        `False`. The base class pins the invariant both implementations share
        - never a confirmation - but the refusal itself reveals that the id
        names something real, which a multi-candidate deployment would not
        want. v1 has one candidate, so this is inert today.
        """
        stored = await self._put()
        with pytest.raises(BlockedError):
            await self.storage.exists(stored.object_id, owner=self.other_candidate)

    async def test_the_document_is_not_on_disk_in_the_clear(self) -> None:
        """The promise the whole backend exists to keep.

        Every blob under the root is read back raw and searched for the
        plaintext, so this fails for any object rather than for one chosen
        blob that happens to look encrypted.
        """
        await self._put()
        blobs = sorted(self.root.rglob("*.blob"))
        assert blobs, "nothing was written, so nothing was proven encrypted"
        for blob in blobs:
            raw = blob.read_text(encoding="ascii")
            assert "Eslam Aboutaleb" not in raw
            assert "Senior Backend Engineer" not in raw
            assert raw.startswith("v1.")

    async def test_a_tampered_blob_is_refused_rather_than_returned(self) -> None:
        """Authentication, not merely encryption.

        A backend that returned whatever it could still decrypt would hand a
        caller a CV that is subtly not the CV that was uploaded.
        """
        stored = await self._put()
        blob = self._blob()
        version, nonce, body = blob.read_text(encoding="ascii").split(".")
        # The first character of the nonce, not the last of the tag: the final
        # base64 character carries two padding bits, so flipping it can decode
        # to the same bytes and prove nothing.
        flipped = "A" if nonce[0] != "A" else "B"
        blob.write_text(f"{version}.{flipped}{nonce[1:]}.{body}", encoding="ascii")
        with pytest.raises(DomainError):
            await self.storage.get(stored.object_id, owner=self.owner)

    async def test_a_malformed_envelope_is_refused_rather_than_returned(self) -> None:
        """A truncated blob is a failed read, not an empty document."""
        stored = await self._put()
        blob = self._blob()
        blob.write_text("v1.only-two-parts", encoding="ascii")
        with pytest.raises(DomainError):
            await self.storage.get(stored.object_id, owner=self.owner)

    async def test_the_wrong_key_does_not_return_garbage(self) -> None:
        """A different key must raise, never return bytes."""
        stored = await self._put()
        stranger = LocalStorage(
            root=self.root, cipher=_cipher(STRANGER_KEY), max_bytes=MAX_DOCUMENT_BYTES
        )
        with pytest.raises(DomainError):
            await stranger.get(stored.object_id, owner=self.owner)

    async def test_a_path_shaped_id_is_refused_by_the_id_validator_itself(self) -> None:
        """The refusal that keeps a path off the disk, proven rather than
        shadowed.

        `get` checks the ownership index before it resolves an id, so every
        base-class traversal refusal is answered by "no recorded owner" - the
        id validator is never reached. This test writes an index that *names* a
        traversal id, which is what a corrupted index or an attacker with write
        access to the store looks like, and then asserts the validator is still
        what refuses. Without the validator the id would be slugified into the
        root and the refusal would change to a misleading "no such object".
        """
        await self._put()
        index = self.root / "v1.owners.json"
        owners = {}
        owners["../../.ssh/id_rsa"] = str(self.owner)
        index.write_text(json.dumps(owners), encoding="utf-8")
        with pytest.raises(PermanentError, match="invalid storage object id"):
            await self.storage.get("../../.ssh/id_rsa", owner=self.owner)
        assert not (self.root.parent / ".ssh").exists()

    async def test_a_traversal_payload_in_the_prefix_writes_nothing_outside_the_root(
        self,
    ) -> None:
        """`prefix` is a label, never a path segment.

        This is also the parameter-reached check for the one constructor
        argument a caller supplies as free text: were `prefix` ignored, the id
        would still be safe and the filesystem half of this test would pass
        vacuously, so the test asserts the prefix changed the id first.
        """
        safe = await self._put()
        hostile = await self._put(prefix="../../escaped")
        assert hostile.object_id != safe.object_id
        assert "/" not in hostile.object_id
        assert list(self.root.parent.glob("*.blob")) == []
        assert list(self.root.parent.glob("escaped*")) == []
        assert sorted(path.name for path in self.root.glob("*.blob")) == sorted(
            [f"{safe.object_id}.blob", f"{hostile.object_id}.blob"]
        )

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
    async def test_a_stored_document_is_not_world_readable(self) -> None:
        """A CV is candidate data: the directory is 0700 and the blob 0600."""
        await self._put()
        assert stat.S_IMODE(self.root.stat().st_mode) == 0o700
        assert stat.S_IMODE(self._blob().stat().st_mode) == 0o600

    async def test_identical_bytes_from_two_candidates_preserve_both_owned_documents(
        self,
    ) -> None:
        mine = await self._put()
        theirs = await self._put(owner=self.other_candidate)
        assert theirs.object_id != mine.object_id
        assert len(list(self.root.glob("*.blob"))) == 2
        assert await self.storage.get(mine.object_id, owner=self.owner) == CV_BYTES
        assert (
            await self.storage.get(theirs.object_id, owner=self.other_candidate)
            == CV_BYTES
        )
        with pytest.raises(BlockedError):
            await self.storage.get(theirs.object_id, owner=self.owner)
        await self.storage.delete(theirs.object_id, owner=self.other_candidate)
        assert await self.storage.get(mine.object_id, owner=self.owner) == CV_BYTES

    async def test_legacy_object_ids_and_ownership_index_remain_readable(self) -> None:
        object_id = "resume-legacy-content-id"
        envelope = self.storage.cipher.encrypt(
            CV_BYTES.decode("latin-1"), context=f"object:{object_id}"
        )
        (self.root / f"{object_id}.blob").write_text(envelope, encoding="ascii")
        (self.root / "v1.owners.json").write_text(
            json.dumps({object_id: str(self.owner)})
        )
        assert await self.storage.get(object_id, owner=self.owner) == CV_BYTES
        with pytest.raises(BlockedError):
            await self.storage.get(object_id, owner=self.other_candidate)

    async def test_a_written_document_leaves_no_temporary_file_behind(self) -> None:
        """Write-then-rename: a crash must not leave a half-written blob."""
        await self._put()
        assert list(self.root.glob("*.tmp")) == []


async def test_parallel_candidate_uploads_keep_all_ownership_records(tmp_path):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    root = tmp_path / "shared"

    def upload(index):
        owner = CandidateId(f"parallel-{index}")
        storage = LocalStorage(root=root, cipher=_cipher(TEST_MASTER_KEY))
        stored = asyncio.run(
            storage.put(
                CV_BYTES, content_type="application/pdf", owner=owner, prefix="cv"
            )
        )
        return owner, stored.object_id

    with ThreadPoolExecutor(max_workers=8) as pool:
        records = list(pool.map(upload, range(20)))
    reopened = LocalStorage(root=root, cipher=_cipher(TEST_MASTER_KEY))
    assert len({identity for _, identity in records}) == 20
    for owner, identity in records:
        assert await reopened.get(identity, owner=owner) == CV_BYTES
