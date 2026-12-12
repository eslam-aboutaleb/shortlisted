"""SQLAlchemy ORM models.

These mirror the Alembic migrations; `alembic revision --autogenerate` compares
against them, so a schema change with no model change (or the reverse) shows up
as a diff rather than as drift.

Domain value objects (`Money`, `Seniority`, `ApplicationStatus`) are deliberately
*not* mapped automatically. `mappers/` contains explicit conversion functions,
so a domain change cannot silently alter a column.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.infrastructure.db.base import Base
from app.infrastructure.db.migrations.versions.v0002_phase1_schema import (
    APPLICATION_STATUSES,
    EMBEDDING_DIMENSIONS,
    JOB_STATUSES,
)
from app.infrastructure.db.migrations.versions.v0014_unmatched_questions import (
    UNMATCHED_QUESTION_CATEGORIES,
    UNMATCHED_QUESTION_FIELD_TYPES,
)


def _embedding() -> Vector:
    """A *fresh* Vector type per column.

    Sharing one `Vector` instance across tables makes pgvector attach it to a
    single parent, which fails at import time with an opaque assertion inside
    SQLAlchemy. A factory keeps each column independent.
    """
    return Vector(EMBEDDING_DIMENSIONS)


class _Base(Base):
    """Shared id and timestamps.

    A declarative mixin: `__abstract__` keeps the mixin itself unmapped, and
    `declared_attr` builds a *fresh* Column per subclass. Sharing one
    `mapped_column` object across tables makes SQLAlchemy attach it to only the
    first parent, which is exactly the assertion this replaces.
    """

    __abstract__ = True

    @declared_attr.directive
    def id(cls) -> Mapped[uuid.UUID]:  # noqa: N805 - SQLAlchemy requires `cls` for declared_attr
        return mapped_column(
            UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
        )

    @declared_attr.directive
    def created_at(cls) -> Mapped[datetime]:  # noqa: N805 - SQLAlchemy requires `cls` for declared_attr
        return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} id={self.id}>"


class _Stamped(_Base):
    """Adds a mutable `updated_at`."""

    __abstract__ = True

    @declared_attr.directive
    def updated_at(cls) -> Mapped[datetime]:  # noqa: N805 - SQLAlchemy requires `cls` for declared_attr
        return mapped_column(
            DateTime(timezone=True),
            server_default=func.now(),
            onupdate=func.now(),
            nullable=False,
        )


class User(_Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("external_subject", name="uq_users_external_subject"),
        UniqueConstraint("candidate_id", name="uq_users_candidate_id"),
    )

    external_subject: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    #: The argon2id digest. `NULL` for a row that has no password yet - an
    #: external-subject row waiting for an OIDC link - and such a row can
    # never authenticate by password. Never the password itself.
    password_hash: Mapped[str | None] = mapped_column(Text)
    #: The account's own `str(id)`, written at registration: the
    #: `candidate_id` every row this user writes carries, so a profile belongs
    #: to exactly one account. Unique, and `NULL` until a user exists to own
    #: one.
    candidate_id: Mapped[str | None] = mapped_column(Text)


class AuthSession(_Base):
    """One issued session: a token digest, an expiry, and a revocation.

    The token is stored only as a digest (`auth/sessions.py`), so a dump of
    this table is not a set of usable credentials. `revoked_at` is what a
    logout sets; an expired row is expired by `expires_at` alone, without
    anything having to write to it.
    """

    __tablename__ = "auth_sessions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_auth_sessions_user_id_users",
            ondelete="CASCADE",
        ),
        UniqueConstraint("token_hash", name="uq_auth_sessions_token_hash"),
        Index("ix_auth_sessions_user_id", "user_id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CandidateProfile(_Stamped):
    __tablename__ = "candidate_profiles"
    __table_args__ = (
        UniqueConstraint("candidate_id", name="uq_candidate_profiles_candidate_id"),
        ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_candidate_profiles_user_id_users",
            ondelete="CASCADE",
        ),
        Index("ix_candidate_profiles_candidate_id", "candidate_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    full_name: Mapped[str] = mapped_column(Text, nullable=False)
    email: Mapped[str] = mapped_column(Text, nullable=False)
    phone: Mapped[str | None] = mapped_column(Text)
    location_city: Mapped[str | None] = mapped_column(Text)
    location_country: Mapped[str | None] = mapped_column(Text)
    headline: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    links: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    original_resume_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    source_content_hash: Mapped[str | None] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(_embedding())


class Resume(_Base):
    __tablename__ = "resumes"
    __table_args__ = (
        UniqueConstraint(
            "candidate_id", "content_hash", name="uq_resumes_candidate_id_content_hash"
        ),
        Index("ix_resumes_candidate_id", "candidate_id"),
        Index("ix_resumes_candidate_id_is_original", "candidate_id", "is_original"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str] = mapped_column(Text, nullable=False)
    storage_object_id: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    # Variant identity (§2.4.1): the label the candidate gave
    # the derivation, how it relates to the upload, and the
    # one-level parent chain. `kind` stores the `ResumeKind`
    # name, so the column default reads as the enum member
    # it denotes.
    label: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="ORIGINAL")
    parent_resume_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # Derived from `kind` when persisting, never written
    # independently: the two must not be able to disagree.
    is_original: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_scanned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    page_count: Mapped[int | None] = mapped_column(Integer)
    text_extracted: Mapped[str | None] = mapped_column(Text)
    # Why the last profile-extraction run failed, and when.
    # NULL when it has not: the worker records a failure, a
    # successful extraction clears it.
    extraction_error: Mapped[str | None] = mapped_column(Text)
    extraction_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    embedding: Mapped[list[float] | None] = mapped_column(_embedding())


class ResumeVersion(_Base):
    __tablename__ = "resume_versions"
    __table_args__ = (
        UniqueConstraint(
            "resume_id", "version_number", name="uq_resume_versions_resume_id_version_number"
        ),
        ForeignKeyConstraint(
            ["resume_id"],
            ["resumes.id"],
            name="fk_resume_versions_resume_id_resumes",
            ondelete="CASCADE",
        ),
        Index("ix_resume_versions_candidate_id", "candidate_id"),
        Index("ix_resume_versions_resume_id", "resume_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    resume_id: Mapped[Any] = mapped_column(UUID(as_uuid=True), nullable=False)
    parent_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    tailored_text: Mapped[str] = mapped_column(Text, nullable=False)
    # The operation list that produced this version (§2.4.8):
    # recorded so the tailoring is reconstructable and
    # auditable, never re-run.
    operations: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    tailoring_rationale: Mapped[str | None] = mapped_column(Text)
    reordered_fact_ids: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    pdf_object_id: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    is_ats_safe: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    validation_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class CareerFact(_Base):
    __tablename__ = "career_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["resume_id"],
            ["resumes.id"],
            name="fk_career_facts_resume_id_resumes",
            ondelete="SET NULL",
        ),
        Index("ix_career_facts_candidate_id", "candidate_id"),
        Index("ix_career_facts_candidate_id_category", "candidate_id", "category"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    resume_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    category: Mapped[str] = mapped_column(Text, nullable=False)
    subcategory: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    organization: Mapped[str | None] = mapped_column(Text)
    started_on: Mapped[date | None] = mapped_column(Date)
    ended_on: Mapped[date | None] = mapped_column(Date)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    months_duration: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)
    # Where the fact came from and how much we trust it. A fact with no
    # evidence cannot be quoted in an application, so the span is stored
    # beside the fact rather than reconstructed.
    origin: Mapped[str] = mapped_column(Text, nullable=False, server_default="cv")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default="1.0")
    allowed_for_application: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    evidence: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    embedding: Mapped[list[float] | None] = mapped_column(_embedding())


class JobSource(_Stamped):
    __tablename__ = "job_sources"
    __table_args__ = (
        UniqueConstraint("candidate_id", "name", name="uq_job_sources_candidate_id_name"),
        Index("ix_job_sources_candidate_id", "candidate_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)


class SourceConfig(_Stamped):
    __tablename__ = "source_configs"
    __table_args__ = (UniqueConstraint("source_name", name="uq_source_configs_source_name"),)

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    source_name: Mapped[str] = mapped_column(Text, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class SourceComplianceOverride(_Base):
    __tablename__ = "source_compliance_overrides"
    __table_args__ = (
        Index("ix_source_compliance_overrides_candidate_id_host", "candidate_id", "host"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    host: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    decided_by: Mapped[str] = mapped_column(Text, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    robots_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class SearchRun(_Stamped):
    __tablename__ = "search_runs"
    __table_args__ = (
        CheckConstraint("status IN ('RUNNING','COMPLETED','FAILED','CANCELLED')", name="status"),
        UniqueConstraint("run_key", name="uq_search_runs_run_key"),
        Index("ix_search_runs_candidate_id", "candidate_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    run_key: Mapped[str] = mapped_column(Text, nullable=False)
    preferences_hash: Mapped[str] = mapped_column(Text, nullable=False)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(Text, default="RUNNING", server_default="RUNNING")
    jobs_discovered: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    jobs_deduplicated: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    jobs_filtered_out: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    #: The shortlist the run actually stored, after the cap: the funnel
    #: arithmetic cannot recover a capped count, so a replay reads it.
    jobs_shortlisted: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    #: Postings kept because their cross-currency floor could not be
    #: evaluated (no rate, a stale rate, no provider wired). Not
    #: rejections — the posting stays — and never silently dropped
    #: either, or an unwired process looks identical to an enforced one.
    salary_unverified: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    #: Query provenance for the overfetch a cycle was allowed to run.
    #: How many postings the sources handed back, how many of them were
    #: unique and still live after every filter and probe, and how much
    #: of the discover cap therefore went unspent. None of the three can
    #: be recovered from the funnel counters — `jobs_discovered` counts
    #: duplicates and dead postings too — so a cycle that under-delivers
    #: shows up as a number instead of as a short list, and the deficit
    #: is what the next cycle is allowed to spend. A row written before
    #: these columns existed reads as zero, which is "nothing recorded"
    #: and never a false carry.
    jobs_fetched_raw: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    jobs_unique_live: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    discover_deficit: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    source_health: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    #: What the cycle searched with, in the words the candidate set: the
    #: roles, technologies and locations the effective preferences carried.
    #: A run has to explain itself later, when the settings that produced it
    #: have changed; the preferences hash alone cannot. `{}` on a row written
    #: before this column existed reads as "not recorded", never as a run
    #: that searched for nothing.
    search_plan: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    error: Mapped[str | None] = mapped_column(Text)


class FitScan(_Stamped):
    """One explicit "start scan" request from the candidate.

    Recommendations come from a judgement, and a judgement needs somebody to
    make it. The candidate asks for a scan; the host agent picks the batch up
    through `get_fit_task` and answers it through `submit_fit`. This row is
    what lets the dashboard say "waiting for the host agent" honestly instead
    of showing an empty list that looks like a failure.

    `ANSWERED` means at least one batch came back. It is not "finished":
    a candidate with hundreds of unjudged postings may run several batches,
    and the row counts what was judged rather than claiming completeness
    nobody checked.
    """

    __tablename__ = "fit_scans"
    __table_args__ = (
        CheckConstraint("status IN ('REQUESTED','ANSWERED','CANCELLED')", name="fit_scans_status"),
        Index("ix_fit_scans_candidate_id_requested_at", "candidate_id", "requested_at"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, default="REQUESTED", server_default="REQUESTED")
    #: How many postings the candidate's request was for, and how many the
    #: host agent has judged so far.
    jobs_requested: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    jobs_reviewed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SearchMatrixEntry(_Stamped):
    __tablename__ = "search_matrix_entries"
    __table_args__ = (
        Index("ix_search_matrix_entries_candidate_id_is_active", "candidate_id", "is_active"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    role_family: Mapped[str] = mapped_column(Text, nullable=False)
    seniority: Mapped[str] = mapped_column(Text, nullable=False)
    locations: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    remote_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    keywords: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    excluded_companies: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    min_salary_egp_annual: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    min_salary_usd_annual: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    currency_floor_mode: Mapped[str] = mapped_column(Text, default="MAX", server_default="MAX")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    max_applications: Mapped[int | None] = mapped_column(Integer)


class FXRateRecord(_Base):
    __tablename__ = "fx_rates"
    __table_args__ = (
        UniqueConstraint(
            "base", "quote", "rate_timestamp", "source", name="uq_fx_rates_pair_timestamp_source"
        ),
        Index("ix_fx_rates_base_quote_timestamp", "base", "quote", "rate_timestamp"),
    )

    base: Mapped[str] = mapped_column(Text, nullable=False)
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(20, 10), nullable=False)
    rate_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)


class Job(_Stamped):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN (" + ",".join(f"'{s}'" for s in JOB_STATUSES) + ")", name="status"
        ),
        CheckConstraint(
            "salary_state IN ('SALARY_KNOWN','SALARY_UNKNOWN','SALARY_STALE')",
            name="salary_state",
        ),
        UniqueConstraint("candidate_id", "fingerprint", name="uq_jobs_candidate_id_fingerprint"),
        Index("ix_jobs_company_normalized", "company_normalized"),
        Index("ix_jobs_posted_at", "posted_at"),
        Index("ix_jobs_status", "status"),
        Index("ix_jobs_candidate_id_status", "candidate_id", "status"),
        Index("ix_jobs_candidate_id_discovered_at", "candidate_id", "discovered_at"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    apply_url: Mapped[str | None] = mapped_column(Text)
    easy_apply: Mapped[bool | None] = mapped_column(Boolean)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    company: Mapped[str] = mapped_column(Text, nullable=False)
    company_normalized: Mapped[str] = mapped_column(Text, nullable=False)
    description_text: Mapped[str] = mapped_column(Text, nullable=False)
    location_raw: Mapped[str | None] = mapped_column(Text)
    locations: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    remote: Mapped[bool | None] = mapped_column(Boolean)
    remote_type: Mapped[str] = mapped_column(Text, default="UNKNOWN", server_default="UNKNOWN")
    seniority: Mapped[str] = mapped_column(Text, default="UNKNOWN", server_default="UNKNOWN")
    employment_type: Mapped[str | None] = mapped_column(Text)
    salary_min: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    salary_max: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    salary_currency: Mapped[str | None] = mapped_column(Text)
    salary_period: Mapped[str] = mapped_column(Text, default="UNKNOWN", server_default="UNKNOWN")
    salary_kind: Mapped[str] = mapped_column(Text, default="UNKNOWN", server_default="UNKNOWN")
    salary_state: Mapped[str] = mapped_column(
        Text, default="SALARY_UNKNOWN", server_default="SALARY_UNKNOWN"
    )
    salary_raw: Mapped[str | None] = mapped_column(Text)
    salary_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    requirements: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    preferred_requirements: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    skills: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    raw_source_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, default="DISCOVERED", server_default="DISCOVERED")
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    embedding: Mapped[list[float] | None] = mapped_column(_embedding())


class JobMatch(_Base):
    __tablename__ = "job_matches"
    __table_args__ = (
        UniqueConstraint("job_id", name="uq_job_matches_job_id"),
        ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name="fk_job_matches_job_id_jobs", ondelete="CASCADE"
        ),
        Index("ix_job_matches_candidate_id", "candidate_id"),
        Index("ix_job_matches_candidate_id_score", "candidate_id", "weighted_score"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    job_id: Mapped[Any] = mapped_column(UUID(as_uuid=True), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    weighted_score: Mapped[float] = mapped_column(Float, nullable=False)
    components: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    strengths: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    gaps: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    model_version: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    is_shortlisted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    scored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class JobNotInterested(_Base):
    """The candidate's own "not interested" decision (plan 41, workstream B).

    Deliberately not a `jobs.status`: the employer's posting is unchanged
    by the candidate's decision, so the two must not share a column. The
    pair is unique per candidate, which makes a re-mark one row rather
    than two, and the row's removal is the whole of "undo".
    """

    __tablename__ = "job_not_interested"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name="fk_job_not_interested_job_id_jobs", ondelete="CASCADE"
        ),
        UniqueConstraint(
            "candidate_id", "job_id", name="uq_job_not_interested_candidate_id_job_id"
        ),
        Index("ix_job_not_interested_candidate_id", "candidate_id"),
        Index("ix_job_not_interested_job_id", "job_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    job_id: Mapped[Any] = mapped_column(UUID(as_uuid=True), nullable=False)
    #: The candidate's own words, or `NULL` when they gave none. Never
    #: an empty string: a blank field is no reason at all.
    reason: Mapped[str | None] = mapped_column(Text)


class UserDecisionRow(_Base):
    """A standing decision the candidate made: approve or skip a posting, or exclude a company.

    `subject_key` is the canonical form the unique constraint matches on, so a
    repeated decision is one row and removing it is a delete.
    """

    __tablename__ = "user_decisions"
    __table_args__ = (
        CheckConstraint("kind IN ('approve','skip','exclude_company')", name="kind"),
        UniqueConstraint(
            "candidate_id", "kind", "subject_key", name="uq_user_decisions_candidate_kind_subject"
        ),
        Index("ix_user_decisions_candidate_id", "candidate_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    subject_key: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)


class Application(_Stamped):
    __tablename__ = "applications"
    __table_args__ = (
        CheckConstraint(
            "status IN (" + ",".join(f"'{s}'" for s in APPLICATION_STATUSES) + ")",
            name="status",
        ),
        CheckConstraint(
            "mode IN ('SEARCH_ONLY','PREPARE_ONLY','FILL_ONLY','REVIEW_AND_SUBMIT','AUTOPILOT')",
            name="mode",
        ),
        CheckConstraint("attempt >= 1", name="attempt_positive"),
        UniqueConstraint(
            "candidate_id", "idempotency_key", name="uq_applications_candidate_id_idempotency_key"
        ),
        ForeignKeyConstraint(["job_id"], ["jobs.id"], name="fk_applications_job_id_jobs"),
        Index("ix_applications_job_id", "job_id"),
        Index("ix_applications_status", "status"),
        Index("ix_applications_candidate_id", "candidate_id"),
        Index("ix_applications_candidate_id_status", "candidate_id", "status"),
        Index("ix_applications_candidate_id_created_at", "candidate_id", "created_at"),
        Index("ix_applications_candidate_activity", "candidate_id", "updated_at", "id"),
        Index(
            "ix_applications_candidate_job_activity", "candidate_id", "job_id", "updated_at", "id"
        ),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    job_id: Mapped[Any] = mapped_column(UUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(Text, default="DISCOVERED", server_default="DISCOVERED")
    mode: Mapped[str] = mapped_column(Text, default="PREPARE_ONLY", server_default="PREPARE_ONLY")
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    submission_token: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=func.text("gen_random_uuid()::text")
    )
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmation_reference: Mapped[str | None] = mapped_column(Text)
    plan_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    confirmation_evidence: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    failure_evidence: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    blocked_reason: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    langgraph_thread_id: Mapped[str | None] = mapped_column(Text)


class ApplicationPlan(_Stamped):
    __tablename__ = "application_plans"
    __table_args__ = (
        UniqueConstraint("application_id", name="uq_application_plans_application_id"),
        ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name="fk_application_plans_application_id_applications",
            ondelete="CASCADE",
        ),
        Index("ix_application_plans_candidate_id", "candidate_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    application_id: Mapped[Any] = mapped_column(UUID(as_uuid=True), nullable=False)
    steps: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default="[]")
    complexity: Mapped[str] = mapped_column(Text, default="STANDARD", server_default="STANDARD")
    requires_manual_assessment: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    ats_hint: Mapped[str | None] = mapped_column(Text)
    estimated_fields: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    resume_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class ApplicationAnswer(_Stamped):
    __tablename__ = "application_answers"
    __table_args__ = (
        CheckConstraint(
            "question_type IN ('TEXT','EMAIL','PHONE','TEXTAREA','SELECT','MULTISELECT',"
            "'CHECKBOX','RADIO','DATE','URL','FILE','SALARY','EEO','CONSENT','UNKNOWN')",
            name="origin",
        ),
        CheckConstraint(
            "origin IN ('PROFILE','RESUME','ANSWER_BANK','INFERRED','MANUAL','DEFAULT','UNKNOWN')",
            name="question_type",
        ),
        ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name="fk_application_answers_application_id_applications",
            ondelete="CASCADE",
        ),
        Index("ix_application_answers_application_id", "application_id"),
        Index("ix_application_answers_candidate_id", "candidate_id"),
        Index("ix_application_answers_needs_user_input", "application_id", "needs_user_input"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    application_id: Mapped[Any] = mapped_column(UUID(as_uuid=True), nullable=False)
    question_type: Mapped[str] = mapped_column(Text, nullable=False)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_question: Mapped[str] = mapped_column(Text, nullable=False)
    field_id: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[str | None] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(Text, default="UNKNOWN", server_default="UNKNOWN")
    confidence: Mapped[float | None] = mapped_column(Float)
    needs_user_input: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    edited_by_user: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    prompt_version: Mapped[str | None] = mapped_column(Text)
    resume_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))


class ApplicationClaim(_Stamped):
    __tablename__ = "application_claims"
    __table_args__ = (
        UniqueConstraint(
            "application_id", "claim_text", name="uq_application_claims_application_id_claim_text"
        ),
        ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name="fk_application_claims_application_id_applications",
            ondelete="CASCADE",
        ),
        Index("ix_application_claims_application_id", "application_id"),
        Index("ix_application_claims_is_verified", "application_id", "is_verified"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    application_id: Mapped[Any] = mapped_column(UUID(as_uuid=True), nullable=False)
    answer_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    claim_text: Mapped[str] = mapped_column(Text, nullable=False)
    claim_type: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    verification_method: Mapped[str] = mapped_column(
        Text, default="DETERMINISTIC", server_default="DETERMINISTIC"
    )
    verifier_note: Mapped[str | None] = mapped_column(Text)


class ApplicationScreenshot(_Base):
    __tablename__ = "application_screenshots"
    __table_args__ = (
        UniqueConstraint(
            "application_id",
            "label",
            "step_index",
            name="uq_application_screenshots_application_id_label",
        ),
        ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name="fk_application_screenshots_application_id_applications",
            ondelete="CASCADE",
        ),
        Index("ix_application_screenshots_application_id", "application_id"),
        Index("ix_application_screenshots_captured_at", "captured_at"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    application_id: Mapped[Any] = mapped_column(UUID(as_uuid=True), nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    step_index: Mapped[int | None] = mapped_column(Integer)
    storage_object_id: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_redacted: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    page_url: Mapped[str | None] = mapped_column(Text)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class AnswerBank(_Stamped):
    __tablename__ = "answer_bank"
    __table_args__ = (
        Index(
            "ix_answer_bank_candidate_id_normalized_question", "candidate_id", "normalized_question"
        ),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_question: Mapped[str] = mapped_column(Text, nullable=False)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    answer_text: Mapped[str] = mapped_column(Text, nullable=False)
    question_type: Mapped[str] = mapped_column(Text, default="TEXT", server_default="TEXT")
    is_preferred: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_eeo: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    embedding: Mapped[list[float] | None] = mapped_column(_embedding())
    times_used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    #: When the candidate approved this answer, and None until they do: the
    #: bank serves an approved answer and nothing else (spec §32). Added by
    #: plan 27, which is the first writer that can record the approval on the
    #: row the bank actually reads.
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Other ways of asking the same question, matched under the normalizer.
    variants: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    #: The employer this answer was written for, and None when it is generic:
    #: a company-specific answer is a draft to adapt, never text to copy.
    company: Mapped[str | None] = mapped_column(Text)
    #: The career facts the answer was grounded in, so a reviewer can see
    #: which part of the CV it came from.
    evidence_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")


class UnmatchedQuestion(_Base):
    """The unanswered-question triage queue (plan 27).

    One row per question the answer pipeline could not match,
    deduplicated by `(candidate_id, normalized_question)` - the
    unique constraint is the dedupe, and it is in the database
    rather than in Python because two runs asking the same
    question at the same time must still produce one row.

    `question_text` holds an AES-256-GCM envelope, not the
    question: the repository seals and opens it, and the
    plaintext exists only in the process that read the form.
    `normalized_question` is the plaintext dedupe key, which
    is a canonical form rather than the question itself.

    There is deliberately no foreign key to `applications`: the
    question outlives the application that asked it, because
    the same question recurs and the row keeps the first one.
    """

    __tablename__ = "unmatched_questions"
    __table_args__ = (
        UniqueConstraint(
            "candidate_id",
            "normalized_question",
            name="uq_unmatched_questions_candidate_id_normalized_question",
        ),
        CheckConstraint(
            "category IN (" + ",".join(f"'{c}'" for c in UNMATCHED_QUESTION_CATEGORIES) + ")",
            name="category",
        ),
        CheckConstraint(
            "field_type IN (" + ",".join(f"'{f}'" for f in UNMATCHED_QUESTION_FIELD_TYPES) + ")",
            name="field_type",
        ),
        Index("ix_unmatched_questions_candidate_id", "candidate_id"),
        Index("ix_unmatched_questions_banked_at", "candidate_id", "banked_at"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    application_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_question: Mapped[str] = mapped_column(Text, nullable=False)
    field_type: Mapped[str] = mapped_column(Text, default="UNKNOWN", server_default="UNKNOWN")
    category: Mapped[str] = mapped_column(Text, default="unknown", server_default="unknown")
    banked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BrowserSession(_Stamped):
    __tablename__ = "browser_sessions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name="fk_browser_sessions_application_id_applications",
            ondelete="CASCADE",
        ),
        Index("ix_browser_sessions_candidate_id_is_active", "candidate_id", "is_active"),
        Index("ix_browser_sessions_application_id", "application_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    application_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ats_name: Mapped[str | None] = mapped_column(Text)
    target_host: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    is_headless: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    current_url: Mapped[str | None] = mapped_column(Text)
    current_step: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    checkpoint: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    interrupt_reason: Mapped[str | None] = mapped_column(Text)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Credential(_Stamped):
    __tablename__ = "credentials"
    __table_args__ = (
        UniqueConstraint(
            "candidate_id",
            "ats_host",
            "username",
            name="uq_credentials_candidate_id_ats_host_username",
        ),
        Index("ix_credentials_candidate_id", "candidate_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    ats_host: Mapped[str] = mapped_column(Text, nullable=False)
    username: Mapped[str] = mapped_column(Text, nullable=False)
    secret_envelope: Mapped[str] = mapped_column(Text, nullable=False)
    encryption_context: Mapped[str] = mapped_column(Text, nullable=False)
    key_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SearchCampaign(_Stamped):
    __tablename__ = "search_campaigns"
    __table_args__ = (
        CheckConstraint("status IN ('ACTIVE','PAUSED','CANCELLED')", name="status"),
        Index("ix_search_campaigns_candidate_id", "candidate_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    eligibility_country: Mapped[str | None] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    preferences: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    preferences_version: Mapped[str] = mapped_column(Text, nullable=False)
    source_names: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_id: Mapped[str | None] = mapped_column(Text)
    policy_version: Mapped[int | None] = mapped_column(Integer)
    last_run_key: Mapped[str | None] = mapped_column(Text)


class WorkflowRun(_Stamped):
    __tablename__ = "workflow_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING','RUNNING','PAUSED','SUCCEEDED','FAILED','CANCELLED')",
            name="status",
        ),
        ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name="fk_workflow_runs_application_id_applications",
            ondelete="CASCADE",
        ),
        Index("ix_workflow_runs_candidate_id", "candidate_id"),
        Index("ix_workflow_runs_status", "status"),
        Index("ix_workflow_runs_application_id", "application_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, default="PENDING", server_default="PENDING")
    application_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    celery_task_id: Mapped[str | None] = mapped_column(Text)
    is_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    pause_reason: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkflowEvent(_Base):
    __tablename__ = "workflow_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workflow_id"],
            ["workflow_runs.id"],
            name="fk_workflow_events_workflow_id_workflow_runs",
            ondelete="CASCADE",
        ),
        Index("ix_workflow_events_workflow_id", "workflow_id"),
        Index("ix_workflow_events_occurred_at", "occurred_at"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    workflow_id: Mapped[Any] = mapped_column(UUID(as_uuid=True), nullable=False)
    step_index: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, default="RUNNING", server_default="RUNNING")
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    error: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Notification(_Base):
    __tablename__ = "notifications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name="fk_notifications_application_id_applications",
            ondelete="CASCADE",
        ),
        Index("ix_notifications_candidate_id_created_at", "candidate_id", "created_at"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    recipient: Mapped[str | None] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    event_name: Mapped[str | None] = mapped_column(Text)
    application_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class Setting(_Stamped):
    __tablename__ = "settings"
    __table_args__ = (UniqueConstraint("candidate_id", "key", name="uq_settings_candidate_id_key"),)

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # Optimistic-concurrency token for PATCH /api/settings: the
    # UPDATE's WHERE clause carries it, so a stale write affects zero
    # rows instead of overwriting a newer edit. The never-persisted
    # baseline is version 0; the first save stores version 1.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")


class PromptVersion(_Base):
    __tablename__ = "prompt_versions"
    __table_args__ = (
        UniqueConstraint("name", "version", name="uq_prompt_versions_name_version"),
        Index("ix_prompt_versions_name_is_active", "name", "is_active"),
    )

    name: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    input_schema: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    output_schema: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class LLMCallLog(_Base):
    __tablename__ = "llm_call_log"
    __table_args__ = (
        Index("ix_llm_call_log_candidate_id_called_at", "candidate_id", "called_at"),
        Index("ix_llm_call_log_application_id", "application_id"),
        Index("ix_llm_call_log_purpose", "purpose"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_hash: Mapped[str] = mapped_column(Text, nullable=False)
    application_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    finish_reason: Mapped[str | None] = mapped_column(Text)
    is_schema_valid: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    error: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(Text)
    called_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IdempotencyKey(_Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("candidate_id", "key", name="uq_idempotency_keys_candidate_id_key"),
        Index("ix_idempotency_keys_expires_at", "expires_at"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    operation: Mapped[str] = mapped_column(Text, nullable=False)
    result_ref: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AutomationPolicy(_Stamped):
    """Stored version of candidate automation policy (Plan 42)."""

    __tablename__ = "automation_policies"
    __table_args__ = (
        Index("ix_automation_policies_candidate_id", "candidate_id"),
        Index("ix_automation_policies_candidate_revoked", "candidate_id", "revoked_at"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    roles: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    locations: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    seniority_levels: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    remote_types: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    source_allowlist: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    excluded_domains: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    excluded_companies: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    min_fit_score: Mapped[int] = mapped_column(Integer, default=60, server_default="60")
    salary_unknown_policy: Mapped[str] = mapped_column(
        Text, default="ACCEPT", server_default="'ACCEPT'"
    )
    max_apps_per_run: Mapped[int] = mapped_column(Integer, default=10, server_default="10")
    max_apps_per_day: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    max_apps_per_week: Mapped[int] = mapped_column(Integer, default=20, server_default="20")
    max_apps_per_employer: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    schedule: Mapped[str | None] = mapped_column(Text)
    is_recurring_submit: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    policy_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BatchRun(_Base):
    """Parent batch run for multi-job execution (Plan 42)."""

    __tablename__ = "batch_runs"
    __table_args__ = (
        UniqueConstraint(
            "candidate_id", "idempotency_key", name="uq_batch_runs_candidate_id_idempotency_key"
        ),
        Index("ix_batch_runs_candidate_id", "candidate_id"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    policy_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    job_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    total: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    succeeded: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    skipped: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    uncertain: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BatchRunItem(_Base):
    """Per-job execution record within a batch run (Plan 42)."""

    __tablename__ = "batch_run_items"
    __table_args__ = (
        UniqueConstraint("batch_run_id", "job_id", name="uq_batch_run_items_batch_run_id_job_id"),
        Index("ix_batch_run_items_batch_run_id", "batch_run_id"),
        Index("ix_batch_run_items_candidate_id", "candidate_id"),
    )

    batch_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    job_id: Mapped[str] = mapped_column(Text, nullable=False)
    application_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(Text, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    policy_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    error_detail: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AssistantThread(_Stamped):
    """Server-persisted assistant chat thread."""

    __tablename__ = "assistant_threads"
    __table_args__ = (Index("ix_assistant_threads_candidate_id", "candidate_id"),)

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    campaign_id: Mapped[str | None] = mapped_column(Text)
    active_application_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, default=dict, server_default="{}"
    )


class AssistantMessage(_Base):
    """Message within an assistant chat thread with provenance tracking."""

    __tablename__ = "assistant_messages"
    __table_args__ = (Index("ix_assistant_messages_thread_id", "thread_id"),)

    thread_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    provenance: Mapped[str] = mapped_column(Text, nullable=False)
    attachments: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, default=dict, server_default="{}"
    )


class ProviderConnection(Base):
    """Per-account restrictions on a deployment-owned provider; no secrets."""

    __tablename__ = "provider_connections"
    __table_args__ = (CheckConstraint("revision > 0", name="ck_provider_connection_revision"),)

    candidate_id: Mapped[str] = mapped_column(Text, primary_key=True)
    service_type: Mapped[str] = mapped_column(Text, primary_key=True)
    provider_id: Mapped[str] = mapped_column(Text, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    allowed_scopes: Mapped[list[str] | None] = mapped_column(ARRAY(Text), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)


class ToolConnection(_Stamped):
    """Connected capability / service credentials and health status."""

    __tablename__ = "tool_connections"
    __table_args__ = (
        UniqueConstraint(
            "candidate_id", "service_type", name="uq_tool_connections_candidate_service"
        ),
        Index("ix_tool_connections_service_type", "service_type"),
    )

    candidate_id: Mapped[str] = mapped_column(Text, nullable=False, default="local-candidate")
    service_type: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, default=dict, server_default="{}"
    )
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)


__all__ = [
    "AnswerBank",
    "Application",
    "ApplicationAnswer",
    "ApplicationClaim",
    "ApplicationPlan",
    "ApplicationScreenshot",
    "AssistantMessage",
    "AssistantThread",
    "AutomationPolicy",
    "BatchRun",
    "BatchRunItem",
    "BrowserSession",
    "CandidateProfile",
    "CareerFact",
    "Credential",
    "FXRateRecord",
    "IdempotencyKey",
    "Job",
    "JobMatch",
    "JobNotInterested",
    "JobSource",
    "LLMCallLog",
    "Notification",
    "PromptVersion",
    "Resume",
    "ResumeVersion",
    "SearchMatrixEntry",
    "SearchRun",
    "Setting",
    "SourceComplianceOverride",
    "SourceConfig",
    "ToolConnection",
    "UnmatchedQuestion",
    "User",
    "UserDecisionRow",
    "WorkflowEvent",
    "WorkflowRun",
]


class ATSStepJournalRow(Base):
    __tablename__ = "ats_step_journal"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    candidate_id: Mapped[str] = mapped_column(Text)
    application_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    session_id: Mapped[str] = mapped_column(Text)
    step_index: Mapped[int] = mapped_column(Integer)
    phase: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BrowserExecutionLeaseRow(Base):
    __tablename__ = "browser_execution_leases"
    application_id: Mapped[str] = mapped_column(Text, primary_key=True)
    candidate_id: Mapped[str] = mapped_column(Text)
    owner: Mapped[str] = mapped_column(Text)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SubmissionAuthorizationRow(Base):
    __tablename__ = "submission_authorizations"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    candidate_id: Mapped[str] = mapped_column(Text)
    application_id: Mapped[str] = mapped_column(Text)
    snapshot_hash: Mapped[str] = mapped_column(Text)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, server_default="false")


class SubmissionAttemptRow(Base):
    __tablename__ = "application_submission_attempts"
    application_id: Mapped[str] = mapped_column(Text, primary_key=True)
    candidate_id: Mapped[str] = mapped_column(Text)
    authorization_id: Mapped[str] = mapped_column(Text)
    snapshot_hash: Mapped[str] = mapped_column(Text)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LLMBudgetEntry(Base):
    __tablename__ = "llm_budget_entries"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    candidate_id: Mapped[str] = mapped_column(Text)
    run_id: Mapped[str | None] = mapped_column(Text)
    application_id: Mapped[str | None] = mapped_column(Text)
    billing_day: Mapped[date] = mapped_column(Date)
    idempotency_key: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    price_version: Mapped[str | None] = mapped_column(Text)
    quoted_max: Mapped[Decimal | None] = mapped_column(Numeric(30, 16))
    actual_cost: Mapped[Decimal | None] = mapped_column(Numeric(30, 16))
    state: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CapabilityOperation(Base):
    """Transport-neutral accepted work; old identities remain readable after key renewal."""

    __tablename__ = "capability_operations"
    __table_args__ = (
        CheckConstraint("revision >= 0", name="revision_nonnegative"),
        CheckConstraint(
            "state IN ('queued','running','needs_user_action','ready_for_review',"
            "'succeeded','failed','cancelled','uncertain')",
            name="valid_state",
        ),
        Index("ix_capability_operations_principal_created_at", "principal", "created_at"),
        Index("ix_capability_operations_state_created_id", "state", "created_at", "id"),
        Index("ix_capability_operations_state_lease", "state", "lease_expires_at"),
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    principal: Mapped[str] = mapped_column(Text, nullable=False)
    tool: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    input_hash: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CapabilityOperationKey(Base):
    """One current operation for each principal/tool/key, locked during renewal."""

    __tablename__ = "capability_operation_keys"
    __table_args__ = (ForeignKeyConstraint(["operation_id"], ["capability_operations.id"]),)
    principal: Mapped[str] = mapped_column(Text, primary_key=True)
    tool: Mapped[str] = mapped_column(Text, primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(Text, primary_key=True)
    operation_id: Mapped[str] = mapped_column(Text, nullable=False)


class McpClientGrant(Base):
    """One explicit account link per OIDC subject and OAuth client."""

    __tablename__ = "mcp_client_grants"
    __table_args__ = (
        UniqueConstraint("issuer", "subject", "client_id", name="uq_mcp_grant_identity"),
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    candidate_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    issuer: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    client_id: Mapped[str] = mapped_column(Text, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class McpRequestWindow(Base):
    """A bounded counter per linked candidate, shared by API replicas."""

    __tablename__ = "mcp_request_windows"
    candidate_id: Mapped[str] = mapped_column(Text, primary_key=True)
    window: Mapped[int] = mapped_column(Integer, nullable=False)
    requests: Mapped[int] = mapped_column(Integer, nullable=False)


class McpOperationAudit(Base):
    """Mutation receipts contain identifiers and state only, never input/output payloads."""

    __tablename__ = "mcp_operation_audit"
    __table_args__ = (Index("ix_mcp_audit_operation_created", "operation_id", "created_at"),)
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    operation_id: Mapped[str] = mapped_column(Text, nullable=False)
    principal: Mapped[str] = mapped_column(Text, nullable=False)
    tool: Mapped[str] = mapped_column(Text, nullable=False)
    event: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AutopilotEvent(Base):
    """One receipt of an autonomous run. Append-only; never a payload.

    ``detail`` carries identifiers and state (job URL, mode, interrupt
    reason), and the one exception is a verification *code* - never the
    mail it was read from.
    """

    __tablename__ = "autopilot_events"
    __table_args__ = (
        Index("ix_autopilot_events_candidate_created", "candidate_id", "created_at"),
        Index("ix_autopilot_events_application", "application_id"),
    )
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    candidate_id: Mapped[str] = mapped_column(Text, nullable=False)
    application_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    job_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    event: Mapped[str] = mapped_column(Text, nullable=False)
    dry_run: Mapped[bool] = mapped_column(nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DashboardHostEvent(Base):
    """One dashboard action awaiting acknowledgement by the connected host."""

    __tablename__ = "dashboard_host_events"
    __table_args__ = (UniqueConstraint("candidate_id", "event_key"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    candidate_id: Mapped[str] = mapped_column(Text, index=True)
    event_key: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    path: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(Text, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    summary: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)


class DashboardHostSession(Base):
    __tablename__ = "dashboard_host_sessions"
    candidate_id: Mapped[str] = mapped_column(Text, primary_key=True)
    session_id: Mapped[str] = mapped_column(Text)
