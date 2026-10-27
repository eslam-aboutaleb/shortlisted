"""Re-evaluate owned, fresh employer evidence for the requested residence country."""

from datetime import datetime, timedelta

from app.domain.common.text_norm import stable_hash
from app.domain.job.remote_eligibility import RemoteEligibilityEvidence, assess_remote_eligibility
from app.domain.ports import JobRecord


def listing_remote_evidence(
    record: JobRecord,
    *,
    country: str | None,
    now: datetime,
) -> RemoteEligibilityEvidence:
    saved = record.raw_source_data.get("agent_listing_evidence", {})
    observed = now
    verified = False
    try:
        observed = datetime.fromisoformat(saved["checked_at"])
        age = now - observed
        verified = (
            saved.get("status") == "refreshed"
            and saved.get("content_hash") == stable_hash(record.description_text)
            and timedelta(0) <= age < timedelta(hours=24)
        )
    except (KeyError, TypeError, ValueError):
        pass
    return assess_remote_eligibility(
        record.description_text,
        candidate_country=country,
        posting_url=record.url,
        observed_at=observed,
        source_name=record.source,
        verified=verified,
    )
