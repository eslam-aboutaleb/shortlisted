"""An approval names one immutable final preview, never a general permission."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.domain.common.errors import NeedsUserActionError


def snapshot_hash(snapshot: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


@dataclass(frozen=True)
class SubmissionAuthorization:
    id: str
    candidate_id: str
    application_id: str
    snapshot_hash: str
    approved_at: datetime
    expires_at: datetime
    scope: str = "SINGLE_APPLICATION"

    def validate(self, candidate: str, application: str, digest: str, now: datetime) -> None:
        if (
            candidate != self.candidate_id
            or application != self.application_id
            or digest != self.snapshot_hash
            or now >= self.expires_at
            or self.scope != "SINGLE_APPLICATION"
        ):
            raise NeedsUserActionError(
                "This approval is expired or the application changed. "
                "Review the final preview again."
            )
