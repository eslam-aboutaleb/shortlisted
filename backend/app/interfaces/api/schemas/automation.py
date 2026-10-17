"""Pydantic schemas for automation policies and batch runs (Plan 42)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AutomationPolicyCreate(BaseModel):
    mode: Literal[
        "DISCOVER_ONLY",
        "PREPARE_ONLY",
        "REVIEW_EACH",
        "BATCH_CONFIRMED",
        "AUTO_APPLY_ELIGIBLE",
    ] = "REVIEW_EACH"
    roles: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    seniority_levels: list[str] = Field(default_factory=list)
    remote_types: list[str] = Field(default_factory=list)
    source_allowlist: list[str] = Field(default_factory=list)
    excluded_domains: list[str] = Field(default_factory=list)
    excluded_companies: list[str] = Field(default_factory=list)
    min_fit_score: int = Field(default=60, ge=0, le=100)
    salary_unknown_policy: Literal["ACCEPT", "REJECT", "PREFER_STATED"] = "ACCEPT"
    max_apps_per_run: int = Field(default=10, ge=1, le=50)
    max_apps_per_day: int = Field(default=5, ge=1, le=50)
    max_apps_per_week: int = Field(default=20, ge=1, le=200)
    max_apps_per_employer: int = Field(default=1, ge=1, le=5)
    schedule: str | None = None
    is_recurring_submit: bool = False


class AutomationPolicyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    candidate_id: str
    mode: str
    roles: list[str]
    locations: list[str]
    seniority_levels: list[str]
    remote_types: list[str]
    source_allowlist: list[str]
    excluded_domains: list[str]
    excluded_companies: list[str]
    min_fit_score: int
    salary_unknown_policy: str
    max_apps_per_run: int
    max_apps_per_day: int
    max_apps_per_week: int
    max_apps_per_employer: int
    schedule: str | None
    is_recurring_submit: bool
    policy_version: int
    confirmed_at: datetime
    revoked_at: datetime | None
    is_active: bool
    allows_auto_submit: bool
    created_at: datetime


class PolicyPreviewResponse(BaseModel):
    mode: str
    filters_summary: str
    sample_matching_roles: list[str]
    estimated_daily_budget: int
    requires_recurring_consent: bool


class BatchStartRequest(BaseModel):
    job_ids: list[str] = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=255)
    mode: Literal[
        "DISCOVER_ONLY",
        "PREPARE_ONLY",
        "REVIEW_EACH",
        "BATCH_CONFIRMED",
        "AUTO_APPLY_ELIGIBLE",
    ] = "REVIEW_EACH"
    policy_id: str | None = None


class BatchRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    candidate_id: str
    mode: str
    status: str
    total: int
    succeeded: int
    failed: int
    skipped: int
    uncertain: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class BatchRunListResponse(BaseModel):
    items: list[BatchRunResponse]


class BatchRunItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    batch_run_id: str
    candidate_id: str
    job_id: str
    application_id: str | None
    status: str
    attempt: int
    policy_version: int
    error_detail: str | None
    created_at: datetime


class BatchItemsResponse(BaseModel):
    items: list[BatchRunItemResponse]
