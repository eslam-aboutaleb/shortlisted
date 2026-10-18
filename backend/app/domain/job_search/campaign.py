"""Persisted search configuration; submission authority lives in automation policy."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.domain.common.ids import CandidateId
from app.domain.job_search.preferences import SearchPreferences


class CampaignStatus(StrEnum):
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True)
class SearchCampaign:
    id: str
    candidate_id: CandidateId
    name: str
    query: str
    preferences: SearchPreferences
    preferences_version: str
    source_names: tuple[str, ...]
    status: CampaignStatus
    revision: int
    policy_id: str | None
    policy_version: int | None
    last_run_key: str | None
    created_at: datetime
    updated_at: datetime
    eligibility_country: str | None = None
