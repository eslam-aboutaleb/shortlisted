"""Encrypted file storage.

The local backend keeps documents under `APP_STORAGE__LOCAL_ROOT`, encrypted,
with filenames derived from the content hash rather than the uploaded name. The
uploaded filename is metadata; it is not a path, and it never becomes one.

Access is gated on `candidate_id`, so a caller cannot fetch another candidate's
resume even with a valid object id. v1 has one candidate, but the check exists
because retro-fitting tenancy is how data leaks.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.domain.common.errors import BlockedError, PermanentError, TransientError
from app.domain.common.ids import CandidateId, slugify
from app.domain.ports import Storage, StoredObject
from app.infrastructure.crypto.cipher import AesGcmCipher

_STORAGE_VERSION = "v1"


@dataclass(frozen=True, slots=True)
class LocalStorage(Storage):
    """Encrypted files on the local filesystem."""

    root: Path
    cipher: AesGcmCipher
    #: Hard ceiling on a single object, so a decompression bomb cannot fill the disk.
    max_bytes: int = 25 * 1024 * 1024

    def __post_init__(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        # Private by default: a CV is candidate data. Not fatal on
        # filesystems without POSIX modes.
        with contextlib.suppress(OSError):
            self.root.chmod(0o700)

    # -- paths -------------------------------------------------------------

    def _path_for(self, object_id: str) -> Path:
        """Resolve an object id to a path, refusing anything off-root.

        The id is validated rather than trusted: a crafted id like
        `../../.ssh/id_rsa` must never escape the storage root.
        """
        if not object_id or "/" in object_id or "\\" in object_id or object_id.startswith("."):
            raise PermanentError(f"invalid storage object id: {object_id!r}")
        safe = slugify(object_id, max_length=120)
        if not safe:
            raise PermanentError(f"invalid storage object id: {object_id!r}")
        path = (self.root / f"{safe}.blob").resolve()
        root = self.root.resolve()
        if not path.is_relative_to(root):
            raise BlockedError(
                "storage object id escapes the storage root",
                details={"object_id": object_id},
                rule="storage_path_traversal",
            )
        return path

    def _owner_path(self) -> Path:
        return self.root / f"{_STORAGE_VERSION}.owners.json"

    # -- writes ------------------------------------------------------------

    async def put(
        self, data: bytes, *, content_type: str, owner: CandidateId, prefix: str
    ) -> StoredObject:
        if not data:
            raise PermanentError("refusing to store an empty document")
        if len(data) > self.max_bytes:
            raise PermanentError(
                f"document is {len(data)} bytes, over the {self.max_bytes} byte limit",
                details={"size": len(data), "limit": self.max_bytes},
            )

        content_hash = hashlib.sha256(data).hexdigest()
        # The id is derived from the content, so re-uploading the same CV
        # returns the same object instead of a duplicate.
        owner_hash = hashlib.sha256(str(owner).encode()).hexdigest()[:16]
        object_id = f"{slugify(prefix, max_length=32)}-{owner_hash}-{content_hash[:32]}"
        envelope = self.cipher.encrypt(data.decode("latin-1"), context=f"object:{object_id}")
        path = self._path_for(object_id)
        # Write-then-rename so a crash cannot leave a half-written blob.
        self._atomic_write(path, envelope)
        _restrict(path)

        self._record_owner(object_id, owner)
        return StoredObject(
            object_id=object_id,
            size_bytes=len(data),
            content_type=content_type,
            content_hash=content_hash,
            created_at=datetime.now(UTC),
        )

    # -- reads -------------------------------------------------------------

    async def get(self, object_id: str, *, owner: CandidateId) -> bytes:
        self._require_owner(object_id, owner)
        path = self._path_for(object_id)
        if not path.exists():
            raise PermanentError(
                f"no stored object {object_id!r}", details={"object_id": object_id}
            )
        envelope = path.read_text(encoding="ascii")
        plaintext = self.cipher.decrypt(envelope, context=f"object:{object_id}")
        # latin-1 is a lossless byte<->codepoint mapping, so the round trip is
        # exact for arbitrary binary data.
        return plaintext.encode("latin-1")

    async def exists(self, object_id: str, *, owner: CandidateId) -> bool:
        try:
            self._require_owner(object_id, owner)
        except PermanentError:
            return False
        return self._path_for(object_id).exists()

    async def delete(self, object_id: str, *, owner: CandidateId) -> None:
        self._require_owner(object_id, owner)
        path = self._path_for(object_id)
        path.unlink(missing_ok=True)

    # -- ownership ---------------------------------------------------------

    def _read_owners(self) -> dict[str, str]:
        path = self._owner_path()
        if not path.exists():
            return {}
        try:
            owners: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise TransientError(
                "the storage ownership index is unreadable; refusing to serve "
                "objects rather than guessing at their owner"
            ) from exc
        return owners

    def _atomic_write(self, path: Path, text: str) -> None:
        # Independent writers never share a temporary filename, including
        # identical uploads from different API processes.
        temp: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="ascii", dir=self.root, suffix=".tmp", delete=False
            ) as handle:
                temp = Path(handle.name)
                handle.write(text)
            temp.replace(path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        _restrict(path)

    def _record_owner(self, object_id: str, owner: CandidateId) -> None:
        # New objects have immutable per-object ownership; there is no shared
        # read/modify/write index whose concurrent writers could lose an owner.
        path = self._path_for(object_id).with_suffix(".owner.json")
        self._atomic_write(path, json.dumps(str(owner)))

    def _require_owner(self, object_id: str, owner: CandidateId) -> None:
        path = self._path_for(object_id).with_suffix(".owner.json")
        if path.exists():
            try:
                recorded = json.loads(path.read_text(encoding="ascii"))
            except (ValueError, OSError) as exc:
                raise TransientError("The storage ownership record is unreadable.") from exc
        else:
            # Existing content-addressed objects retain their original IDs.
            recorded = self._read_owners().get(object_id)
        if recorded is None:
            raise PermanentError(
                f"object {object_id!r} has no recorded owner", details={"object_id": object_id}
            )
        if recorded != str(owner):
            raise BlockedError(
                "this object belongs to a different candidate",
                details={"object_id": object_id},
                rule="storage_owner_mismatch",
            )


def _restrict(path: Path) -> None:
    """Best-effort 0600. A CV is not world-readable."""
    with contextlib.suppress(OSError):
        path.chmod(0o600)


def build_storage(root: Path, cipher: AesGcmCipher, *, max_bytes: int) -> LocalStorage:
    return LocalStorage(root=root, cipher=cipher, max_bytes=max_bytes)


def wipe(root: Path) -> None:
    """Delete every stored object. Used by `make clean` and by test teardown."""
    if root.exists():
        shutil.rmtree(root)


__all__ = ["LocalStorage", "build_storage", "wipe"]
