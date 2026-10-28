"""Search campaign snapshots reuse candidate preferences and automation policy."""

import json
from dataclasses import replace
from datetime import datetime

from app.domain.automation.policy import PolicyRecord
from app.domain.common.ids import CandidateId
from app.domain.common.text_norm import stable_hash
from app.domain.job.workplace import RemoteType
from app.domain.job_search.campaign import CampaignStatus, SearchCampaign
from app.domain.job_search.preferences import RemoteScope, SearchPreferences


def new_campaign(
    *,
    campaign_id: str,
    candidate_id: CandidateId,
    name: str,
    query: str,
    preferences: SearchPreferences,
    source_names: tuple[str, ...],
    policy: PolicyRecord | None,
    now: datetime,
    roles: tuple[str, ...] | None = None,
    locations: tuple[str, ...] | None = None,
    remote_scope: RemoteScope | None = None,
    eligibility_country: str | None = None,
    workplace_types: tuple[RemoteType, ...] | None = None,
    technologies: tuple[str, ...] | None = None,
) -> SearchCampaign:
    snapshot = replace(
        preferences,
        included_roles=roles if roles is not None else (query,),
        locations=locations if locations is not None else preferences.locations,
        remote_scope=remote_scope if remote_scope is not None else preferences.remote_scope,
        workplace_types=workplace_types
        if workplace_types is not None
        else preferences.workplace_types,
        technologies=technologies if technologies is not None else preferences.technologies,
    )
    return SearchCampaign(
        id=campaign_id,
        candidate_id=candidate_id,
        name=name,
        query=query,
        preferences=snapshot,
        preferences_version=stable_hash(json.dumps(snapshot.to_dict(), sort_keys=True)),
        source_names=source_names,
        status=CampaignStatus.ACTIVE,
        revision=1,
        policy_id=policy.id if policy is not None else None,
        policy_version=policy.policy_version if policy is not None else None,
        last_run_key=None,
        created_at=now,
        updated_at=now,
        eligibility_country=eligibility_country,
    )
