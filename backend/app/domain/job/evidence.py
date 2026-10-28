"""Compatibility projection of verified residence evidence for existing clients."""

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal

from app.domain.job.job import Job
from app.domain.job.remote_eligibility import EligibilityStatus, assess_remote_eligibility


@dataclass(frozen=True, slots=True)
class GeographicEvidence:
    state: Literal["confirmed", "excluded", "unknown"]
    country: str | None
    reason: str
    source_url: str
    excerpt: str
    checked_at: str
    scope: str = "geographic_hiring"
    work_authorization: str = "unknown"
    remote_eligibility: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def geographic_evidence(
    job: Job, *, country: str | None, checked_at: datetime, details_verified: bool
) -> GeographicEvidence:
    result = assess_remote_eligibility(
        job.description,
        candidate_country=country,
        posting_url=job.job_url,
        observed_at=checked_at,
        source_name=job.source,
        verified=details_verified,
    )
    states: dict[EligibilityStatus, Literal["confirmed", "excluded", "unknown"]] = {
        EligibilityStatus.ELIGIBLE: "confirmed",
        EligibilityStatus.INELIGIBLE: "excluded",
        EligibilityStatus.UNKNOWN: "unknown",
        EligibilityStatus.CONFLICT: "unknown",
    }
    reasons = {
        EligibilityStatus.ELIGIBLE: "Verified posting explicitly includes this residence country",
        EligibilityStatus.INELIGIBLE: "Verified posting excludes this residence country",
        EligibilityStatus.UNKNOWN: "Residence eligibility requires verification",
        EligibilityStatus.CONFLICT: "Conflicting residence restrictions require review",
    }
    return GeographicEvidence(
        states[result.status],
        country,
        reasons[result.status],
        job.job_url,
        " | ".join(result.supporting_excerpts),
        checked_at.isoformat(),
        remote_eligibility=result.to_dict(),
    )
