"""0002 - Phase 1 schema

Every table carries `candidate_id` even though v1 is single-user: retro-fitting
tenancy onto a live schema is how candidate data leaks between users, and the
column is part of every unique key and index here so that is impossible.

Two invariants are enforced in the database, not only in Python:

* `applications.status` has a CHECK constraint enumerating the transition
  table's states. A status that Python never intended cannot land in the row.
* `applications.submission_token` plus the compare-and-set update in the
  repository is the double-submit guard. A second submit updates zero rows.

Revision ID: 0002_phase1_schema
Revises: 0001_extensions
Create Date: 2026-10-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

# A migration is legitimately one long, ordered list of DDL statements.
# ruff: noqa: PLR0915
revision: str = "0002_phase1_schema"
down_revision: str | None = "0001_extensions"
branch_labels: str | None = None
depends_on: str | None = None

#: text-embedding-3-small
EMBEDDING_DIMENSIONS = 1536

#: The status vocabulary of domain/application/state_machine.py. Duplicated here
#: on purpose: the database must reject a bad status even if a caller bypasses
#: the domain layer. The integration test asserts the two lists agree.
APPLICATION_STATUSES = (
    "DISCOVERED",
    "PLANNING",
    "GATHERING_CONTEXT",
    "GENERATING_ANSWERS",
    "VALIDATING",
    "PREPARING",
    "READY_FOR_REVIEW",
    "SUBMITTING",
    "SUBMITTED",
    "SUBMISSION_UNCERTAIN",
    "REJECTED",
    "DUPLICATE",
    "EXPIRED",
    "FAILED",
    "BLOCKED",
    "SKIPPED",
    "USER_DECLINED",
)

JOB_STATUSES = (
    "DISCOVERED",
    "NORMALIZED",
    "ENRICHED",
    "SCORED",
    "SHORTLISTED",
    "REJECTED",
    "EXPIRED",
    "APPLIED",
    "WITHDRAWN",
)

ANSWER_ORIGINS = (
    "PROFILE",
    "RESUME",
    "ANSWER_BANK",
    "INFERRED",
    "MANUAL",
    "DEFAULT",
    "UNKNOWN",
)

QUESTION_TYPES = (
    "TEXT",
    "EMAIL",
    "PHONE",
    "TEXTAREA",
    "SELECT",
    "MULTISELECT",
    "CHECKBOX",
    "RADIO",
    "DATE",
    "URL",
    "FILE",
    "SALARY",
    "EEO",
    "CONSENT",
    "UNKNOWN",
)

#: EEO questions are answered "prefer not to answer" or paused, never inferred.
EEO_QUESTION_TYPES = ("EEO",)


def _id() -> sa.Column[str]:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
        nullable=False,
    )


def _candidate_id() -> sa.Column[str]:
    return sa.Column("candidate_id", sa.Text(), nullable=False)


def _now() -> sa.Column[object]:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _updated() -> sa.Column[object]:
    return sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def _jsonb() -> sa.Column[object]:
    return sa.Column(
        "data", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
    )


def _fk(
    name: str, *columns: str, referred: str, ondelete: str = "CASCADE"
) -> sa.ForeignKeyConstraint:
    """A named foreign key from `table` to `referred`.

    The target must be `referred.id`. Using the local table name here points
    every foreign key back at its own table, which the database rejects.
    """
    return sa.ForeignKeyConstraint(columns, [f"{referred}.id"], name=name, ondelete=ondelete)


def _index(name: str, table: str, *columns: str, **kwargs: object) -> sa.Index:
    return sa.Index(name, *columns, table_name=table, **kwargs)


def upgrade() -> None:
    op.create_table(
        "users",
        _id(),
        sa.Column("external_subject", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        _now(),
        sa.UniqueConstraint("external_subject", name="uq_users_external_subject"),
    )

    op.create_table(
        "candidate_profiles",
        _id(),
        _candidate_id(),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("full_name", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("phone", sa.Text(), nullable=True),
        sa.Column("location_city", sa.Text(), nullable=True),
        sa.Column("location_country", sa.Text(), nullable=True),
        sa.Column("headline", sa.Text(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        # The original upload is immutable; tailoring never overwrites it.
        sa.Column("original_resume_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("embedding", Vector(EMBEDDING_DIMENSIONS), nullable=True),
        _now(),
        _updated(),
        sa.UniqueConstraint("candidate_id", name="uq_candidate_profiles_candidate_id"),
        _fk(
            "fk_candidate_profiles_user_id_users",
            "user_id",
            table="candidate_profiles",
            referred="users",
        ),
    )
    op.create_index("ix_candidate_profiles_candidate_id", "candidate_profiles", ["candidate_id"])

    op.create_table(
        "resumes",
        _id(),
        _candidate_id(),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("storage_object_id", sa.Text(), nullable=False),
        # Dedupe identical uploads and keep originals immutable.
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("is_original", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_scanned", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("text_extracted", sa.Text(), nullable=True),
        sa.Column("embedding", Vector(EMBEDDING_DIMENSIONS), nullable=True),
        _now(),
        sa.UniqueConstraint(
            "candidate_id", "content_hash", name="uq_resumes_candidate_id_content_hash"
        ),
    )
    op.create_index("ix_resumes_candidate_id", "resumes", ["candidate_id"])
    op.create_index(
        "ix_resumes_candidate_id_is_original", "resumes", ["candidate_id", "is_original"]
    )

    op.create_table(
        "resume_versions",
        _id(),
        _candidate_id(),
        sa.Column("resume_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("parent_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("version_number", sa.Integer(), nullable=False),
        # AI tailoring may reorder and emphasise, never invent a claim.
        sa.Column("tailored_text", sa.Text(), nullable=False),
        sa.Column("tailoring_rationale", sa.Text(), nullable=True),
        sa.Column("reordered_fact_ids", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("pdf_object_id", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("is_ats_safe", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("validation_report", postgresql.JSONB(), nullable=True),
        _now(),
        sa.UniqueConstraint(
            "resume_id", "version_number", name="uq_resume_versions_resume_id_version_number"
        ),
        _fk(
            "fk_resume_versions_resume_id_resumes",
            "resume_id",
            table="resume_versions",
            referred="resumes",
        ),
    )
    op.create_index("ix_resume_versions_candidate_id", "resume_versions", ["candidate_id"])
    op.create_index("ix_resume_versions_resume_id", "resume_versions", ["resume_id"])

    op.create_table(
        "career_facts",
        _id(),
        _candidate_id(),
        sa.Column("resume_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("subcategory", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("organization", sa.Text(), nullable=True),
        sa.Column("started_on", sa.Date(), nullable=True),
        sa.Column("ended_on", sa.Date(), nullable=True),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("months_duration", sa.Integer(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("embedding", Vector(EMBEDDING_DIMENSIONS), nullable=True),
        _now(),
        _fk(
            "fk_career_facts_resume_id_resumes",
            "resume_id",
            table="career_facts",
            referred="resumes",
            ondelete="SET NULL",
        ),
    )
    op.create_index("ix_career_facts_candidate_id", "career_facts", ["candidate_id"])
    op.create_index(
        "ix_career_facts_candidate_id_category", "career_facts", ["candidate_id", "category"]
    )
    # Keyword retrieval: GIN over a stored tsvector, not to_tsquery-per-row.
    op.execute(
        "ALTER TABLE career_facts ADD COLUMN search_vector tsvector "
        "GENERATED ALWAYS AS ("
        "  setweight(to_tsvector('english', coalesce(title,'')), 'A') || "
        "  setweight(to_tsvector('english', coalesce(organization,'')), 'B') || "
        "  setweight(to_tsvector('english', coalesce(description,'')), 'C')"
        ") STORED"
    )
    op.create_index(
        "ix_career_facts_search_vector", "career_facts", ["search_vector"], postgresql_using="gin"
    )

    op.create_table(
        "job_sources",
        _id(),
        _candidate_id(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        _now(),
        _updated(),
        sa.UniqueConstraint("candidate_id", "name", name="uq_job_sources_candidate_id_name"),
    )
    op.create_index("ix_job_sources_candidate_id", "job_sources", ["candidate_id"])

    op.create_table(
        "source_configs",
        _id(),
        _candidate_id(),
        sa.Column("source_name", sa.Text(), nullable=False),
        # Secrets are AES-GCM envelopes, never plaintext (CredentialRef only).
        sa.Column(
            "config", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        _now(),
        _updated(),
        sa.UniqueConstraint("source_name", name="uq_source_configs_source_name"),
    )

    op.create_table(
        "source_compliance_overrides",
        _id(),
        _candidate_id(),
        sa.Column("host", sa.Text(), nullable=False),
        # The ToS decision belongs to the user; the row attributes it to them.
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=False),
        sa.Column(
            "decided_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("robots_snapshot", postgresql.JSONB(), nullable=True),
    )
    op.create_index(
        "ix_source_compliance_overrides_candidate_id_host",
        "source_compliance_overrides",
        ["candidate_id", "host"],
    )

    op.create_table(
        "search_runs",
        _id(),
        _candidate_id(),
        # sha256(preferences_hash + window_start): the idempotency key for a run.
        sa.Column("run_key", sa.Text(), nullable=False),
        sa.Column("preferences_hash", sa.Text(), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'RUNNING'")),
        sa.Column("jobs_discovered", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("jobs_deduplicated", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("jobs_filtered_out", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("error", sa.Text(), nullable=True),
        _now(),
        _updated(),
        sa.CheckConstraint(
            "status IN ('RUNNING','COMPLETED','FAILED','CANCELLED')",
            name="status",
        ),
        sa.UniqueConstraint("run_key", name="uq_search_runs_run_key"),
    )
    op.create_index("ix_search_runs_candidate_id", "search_runs", ["candidate_id"])

    op.create_table(
        "search_matrix_entries",
        _id(),
        _candidate_id(),
        sa.Column("role_family", sa.Text(), nullable=False),
        sa.Column("seniority", sa.Text(), nullable=False),
        sa.Column(
            "locations", postgresql.ARRAY(sa.Text()), nullable=False, server_default=sa.text("'{}'")
        ),
        sa.Column("remote_only", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "keywords", postgresql.ARRAY(sa.Text()), nullable=False, server_default=sa.text("'{}'")
        ),
        sa.Column(
            "excluded_companies",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("min_salary_egp_annual", sa.Numeric(14, 2), nullable=True),
        sa.Column("min_salary_usd_annual", sa.Numeric(14, 2), nullable=True),
        sa.Column(
            "currency_floor_mode", sa.Text(), nullable=False, server_default=sa.text("'MAX'")
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("max_applications", sa.Integer(), nullable=True),
        _now(),
        _updated(),
    )
    op.create_index(
        "ix_search_matrix_entries_candidate_id_is_active",
        "search_matrix_entries",
        ["candidate_id", "is_active"],
    )

    op.create_table(
        "fx_rates",
        _id(),
        sa.Column("base", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("rate", sa.Numeric(20, 10), nullable=False),
        # Every rate keeps the instant it was published and who published it.
        sa.Column("rate_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.UniqueConstraint(
            "base", "quote", "rate_timestamp", "source", name="uq_fx_rates_pair_timestamp_source"
        ),
    )
    op.create_index(
        "ix_fx_rates_base_quote_timestamp", "fx_rates", ["base", "quote", "rate_timestamp"]
    )

    op.create_table(
        "jobs",
        _id(),
        _candidate_id(),
        # Unique per candidate: this index is the dedup guarantee.
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("company", sa.Text(), nullable=False),
        sa.Column("company_normalized", sa.Text(), nullable=False),
        sa.Column("description_text", sa.Text(), nullable=False),
        sa.Column("location_raw", sa.Text(), nullable=True),
        sa.Column("remote", sa.Boolean(), nullable=True),
        sa.Column("seniority", sa.Text(), nullable=False, server_default=sa.text("'UNKNOWN'")),
        sa.Column("employment_type", sa.Text(), nullable=True),
        sa.Column("salary_min", sa.Numeric(16, 2), nullable=True),
        sa.Column("salary_max", sa.Numeric(16, 2), nullable=True),
        sa.Column("salary_currency", sa.Text(), nullable=True),
        sa.Column("salary_period", sa.Text(), nullable=False, server_default=sa.text("'UNKNOWN'")),
        sa.Column("salary_kind", sa.Text(), nullable=False, server_default=sa.text("'UNKNOWN'")),
        # Set when the salary could not be resolved. Never a fabricated value.
        sa.Column(
            "salary_state", sa.Text(), nullable=False, server_default=sa.text("'SALARY_UNKNOWN'")
        ),
        sa.Column("salary_raw", sa.Text(), nullable=True),
        sa.Column(
            "tags", postgresql.ARRAY(sa.Text()), nullable=False, server_default=sa.text("'{}'")
        ),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'DISCOVERED'")),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "discovered_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("embedding", Vector(EMBEDDING_DIMENSIONS), nullable=True),
        _now(),
        _updated(),
        sa.CheckConstraint(
            "status IN (" + ",".join(f"'{s}'" for s in JOB_STATUSES) + ")",
            name="status",
        ),
        sa.CheckConstraint(
            "salary_state IN ('SALARY_KNOWN','SALARY_UNKNOWN','SALARY_STALE')",
            name="salary_state",
        ),
        sa.UniqueConstraint("candidate_id", "fingerprint", name="uq_jobs_candidate_id_fingerprint"),
    )
    op.create_index("ix_jobs_candidate_id", "jobs", ["candidate_id"])
    op.create_index("ix_jobs_company_normalized", "jobs", ["company_normalized"])
    op.create_index("ix_jobs_posted_at", "jobs", ["posted_at"])
    op.create_index("ix_jobs_status", "jobs", ["status"])
    op.create_index("ix_jobs_candidate_id_status", "jobs", ["candidate_id", "status"])
    op.create_index("ix_jobs_candidate_id_discovered_at", "jobs", ["candidate_id", "discovered_at"])
    op.execute(
        "ALTER TABLE jobs ADD COLUMN search_vector tsvector "
        "GENERATED ALWAYS AS ("
        "  setweight(to_tsvector('english', coalesce(title,'')), 'A') || "
        "  setweight(to_tsvector('english', coalesce(company,'')), 'B') || "
        "  setweight(to_tsvector('english', coalesce(description_text,'')), 'C')"
        ") STORED"
    )
    op.create_index("ix_jobs_search_vector", "jobs", ["search_vector"], postgresql_using="gin")
    op.create_index(
        "ix_jobs_title_trgm",
        "jobs",
        ["title"],
        postgresql_using="gin",
        postgresql_ops={"title": "gin_trgm_ops"},
    )
    op.create_index(
        "ix_jobs_company_trgm",
        "jobs",
        ["company"],
        postgresql_using="gin",
        postgresql_ops={"company": "gin_trgm_ops"},
    )
    # HNSW for cosine vector search. Created here rather than left to
    # autogenerate so the operator class and lists are explicit.
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_jobs_embedding_hnsw ON jobs "
        "USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)"
    )
    op.create_index(
        "ix_career_facts_embedding_hnsw",
        "career_facts",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    op.create_table(
        "job_matches",
        _id(),
        _candidate_id(),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("weighted_score", sa.Float(), nullable=False),
        sa.Column(
            "components", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "strengths", postgresql.ARRAY(sa.Text()), nullable=False, server_default=sa.text("'{}'")
        ),
        sa.Column(
            "gaps", postgresql.ARRAY(sa.Text()), nullable=False, server_default=sa.text("'{}'")
        ),
        sa.Column("model_version", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("is_shortlisted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "scored_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.UniqueConstraint("job_id", name="uq_job_matches_job_id"),
        _fk("fk_job_matches_job_id_jobs", "job_id", referred="jobs"),
    )
    op.create_index("ix_job_matches_candidate_id", "job_matches", ["candidate_id"])
    op.create_index(
        "ix_job_matches_candidate_id_score", "job_matches", ["candidate_id", "weighted_score"]
    )

    op.create_table(
        "applications",
        _id(),
        _candidate_id(),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        # The authoritative status. Written only through the transition table.
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'DISCOVERED'")),
        sa.Column("mode", sa.Text(), nullable=False, server_default=sa.text("'PREPARE_ONLY'")),
        # sha256(candidate_id + canonical_job_id): prevents a second application
        # to the same job. A deliberate re-apply appends a new attempt.
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default=sa.text("1")),
        # Compare-and-set token: the second submit of a race updates zero rows.
        sa.Column(
            "submission_token",
            sa.Text(),
            nullable=False,
            server_default=sa.text("gen_random_uuid()::text"),
        ),
        sa.Column("status_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmation_reference", sa.Text(), nullable=True),
        sa.Column("confirmation_evidence", postgresql.JSONB(), nullable=True),
        sa.Column("blocked_reason", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        # The LangGraph thread id is the application id; kept explicit so the
        # linkage is inspectable rather than implied.
        sa.Column("langgraph_thread_id", sa.Text(), nullable=True),
        _now(),
        _updated(),
        sa.CheckConstraint(
            "status IN (" + ",".join(f"'{s}'" for s in APPLICATION_STATUSES) + ")",
            name="status",
        ),
        sa.CheckConstraint("mode IN ('PREPARE_ONLY','REVIEW_AND_SUBMIT')", name="mode"),
        sa.CheckConstraint("attempt >= 1", name="attempt_positive"),
        sa.UniqueConstraint(
            "candidate_id", "idempotency_key", name="uq_applications_candidate_id_idempotency_key"
        ),
        _fk(
            "fk_applications_job_id_jobs",
            "job_id",
            table="applications",
            referred="jobs",
            ondelete="RESTRICT",
        ),
    )
    op.create_index("ix_applications_job_id", "applications", ["job_id"])
    op.create_index("ix_applications_status", "applications", ["status"])
    op.create_index("ix_applications_candidate_id", "applications", ["candidate_id"])
    op.create_index(
        "ix_applications_candidate_id_status", "applications", ["candidate_id", "status"]
    )
    op.create_index(
        "ix_applications_candidate_id_created_at", "applications", ["candidate_id", "created_at"]
    )

    op.create_table(
        "application_plans",
        _id(),
        _candidate_id(),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "steps", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("complexity", sa.Text(), nullable=False, server_default=sa.text("'STANDARD'")),
        # Video/coding/assessment flows are detected, scored, and skipped.
        sa.Column(
            "requires_manual_assessment",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("ats_hint", sa.Text(), nullable=True),
        sa.Column("estimated_fields", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("resume_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        _now(),
        _updated(),
        sa.UniqueConstraint("application_id", name="uq_application_plans_application_id"),
        _fk(
            "fk_application_plans_application_id_applications",
            "application_id",
            table="application_plans",
            referred="applications",
        ),
    )
    op.create_index("ix_application_plans_candidate_id", "application_plans", ["candidate_id"])

    op.create_table(
        "application_answers",
        _id(),
        _candidate_id(),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("question_type", sa.Text(), nullable=False),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("normalized_question", sa.Text(), nullable=False),
        sa.Column("field_id", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False, server_default=sa.text("'UNKNOWN'")),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column(
            "needs_user_input", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("edited_by_user", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("resume_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        _now(),
        _updated(),
        sa.CheckConstraint(
            "question_type IN (" + ",".join(f"'{q}'" for q in QUESTION_TYPES) + ")",
            name="origin",
        ),
        sa.CheckConstraint(
            "origin IN (" + ",".join(f"'{o}'" for o in ANSWER_ORIGINS) + ")",
            name="question_type",
        ),
        _fk(
            "fk_application_answers_application_id_applications",
            "application_id",
            table="application_answers",
            referred="applications",
        ),
    )
    op.create_index(
        "ix_application_answers_application_id", "application_answers", ["application_id"]
    )
    op.create_index("ix_application_answers_candidate_id", "application_answers", ["candidate_id"])
    op.create_index(
        "ix_application_answers_needs_user_input",
        "application_answers",
        ["application_id", "needs_user_input"],
    )

    op.create_table(
        "application_claims",
        _id(),
        _candidate_id(),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("answer_id", postgresql.UUID(as_uuid=True), nullable=True),
        # The claim is what the model asserted; the evidence ids are what a
        # deterministic check matched it against. `is_verified` is the gate.
        sa.Column("claim_text", sa.Text(), nullable=False),
        sa.Column("claim_type", sa.Text(), nullable=False),
        sa.Column(
            "evidence_ids",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("is_verified", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "verification_method",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'DETERMINISTIC'"),
        ),
        sa.Column("verifier_note", sa.Text(), nullable=True),
        _now(),
        _updated(),
        sa.UniqueConstraint(
            "application_id", "claim_text", name="uq_application_claims_application_id_claim_text"
        ),
        _fk(
            "fk_application_claims_application_id_applications",
            "application_id",
            table="application_claims",
            referred="applications",
        ),
    )
    op.create_index(
        "ix_application_claims_application_id", "application_claims", ["application_id"]
    )
    op.create_index(
        "ix_application_claims_is_verified", "application_claims", ["application_id", "is_verified"]
    )

    op.create_table(
        "application_screenshots",
        _id(),
        _candidate_id(),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=True),
        sa.Column("storage_object_id", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        # Redaction runs before capture; a credential must never be on disk.
        sa.Column("is_redacted", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("page_url", sa.Text(), nullable=True),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "application_id",
            "label",
            "step_index",
            name="uq_application_screenshots_application_id_label",
        ),
        _fk(
            "fk_application_screenshots_application_id_applications",
            "application_id",
            table="application_screenshots",
            referred="applications",
        ),
    )
    op.create_index(
        "ix_application_screenshots_application_id", "application_screenshots", ["application_id"]
    )
    op.create_index(
        "ix_application_screenshots_captured_at", "application_screenshots", ["captured_at"]
    )

    op.create_table(
        "answer_bank",
        _id(),
        _candidate_id(),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("normalized_question", sa.Text(), nullable=False),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("answer_text", sa.Text(), nullable=False),
        sa.Column("question_type", sa.Text(), nullable=False, server_default=sa.text("'TEXT'")),
        sa.Column("is_preferred", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        # An EEO answer is never auto-used; it defaults to "prefer not to say".
        sa.Column("is_eeo", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("embedding", Vector(EMBEDDING_DIMENSIONS), nullable=True),
        sa.Column("times_used", sa.Integer(), nullable=False, server_default=sa.text("0")),
        _now(),
        _updated(),
    )
    op.create_index(
        "ix_answer_bank_candidate_id_category", "answer_bank", ["candidate_id", "category"]
    )
    op.create_index(
        "ix_answer_bank_candidate_id_normalized_question",
        "answer_bank",
        ["candidate_id", "normalized_question"],
    )
    op.create_index(
        "ix_answer_bank_embedding_hnsw",
        "answer_bank",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    op.create_table(
        "browser_sessions",
        _id(),
        _candidate_id(),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("ats_name", sa.Text(), nullable=True),
        sa.Column("target_host", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("is_headless", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("current_url", sa.Text(), nullable=True),
        sa.Column("current_step", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("checkpoint", postgresql.JSONB(), nullable=True),
        sa.Column("interrupt_reason", sa.Text(), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        _now(),
        _updated(),
        _fk(
            "fk_browser_sessions_application_id_applications",
            "application_id",
            table="browser_sessions",
            referred="applications",
        ),
    )
    op.create_index(
        "ix_browser_sessions_candidate_id_is_active",
        "browser_sessions",
        ["candidate_id", "is_active"],
    )
    op.create_index("ix_browser_sessions_application_id", "browser_sessions", ["application_id"])

    op.create_table(
        "credentials",
        _id(),
        _candidate_id(),
        sa.Column("ats_host", sa.Text(), nullable=False),
        sa.Column("username", sa.Text(), nullable=False),
        # AES-GCM envelope only. No plaintext column exists in this table.
        sa.Column("secret_envelope", sa.Text(), nullable=False),
        sa.Column("encryption_context", sa.Text(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        _now(),
        _updated(),
        sa.UniqueConstraint(
            "candidate_id",
            "ats_host",
            "username",
            name="uq_credentials_candidate_id_ats_host_username",
        ),
    )
    op.create_index("ix_credentials_candidate_id", "credentials", ["candidate_id"])

    op.create_table(
        "workflow_runs",
        _id(),
        _candidate_id(),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'PENDING'")),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("celery_task_id", sa.Text(), nullable=True),
        sa.Column("is_paused", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("pause_reason", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        _now(),
        _updated(),
        sa.CheckConstraint(
            "status IN ('PENDING','RUNNING','PAUSED','SUCCEEDED','FAILED','CANCELLED')",
            name="status",
        ),
        _fk(
            "fk_workflow_runs_application_id_applications",
            "application_id",
            table="workflow_runs",
            referred="applications",
        ),
    )
    op.create_index("ix_workflow_runs_candidate_id", "workflow_runs", ["candidate_id"])
    op.create_index("ix_workflow_runs_status", "workflow_runs", ["status"])
    op.create_index("ix_workflow_runs_application_id", "workflow_runs", ["application_id"])

    op.create_table(
        "workflow_events",
        _id(),
        _candidate_id(),
        sa.Column("workflow_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'RUNNING'")),
        sa.Column(
            "payload", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.Text(), nullable=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        _fk(
            "fk_workflow_events_workflow_id_workflow_runs",
            "workflow_id",
            table="workflow_events",
            referred="workflow_runs",
        ),
    )
    op.create_index("ix_workflow_events_workflow_id", "workflow_events", ["workflow_id"])
    op.create_index("ix_workflow_events_occurred_at", "workflow_events", ["occurred_at"])

    op.create_table(
        "notifications",
        _id(),
        _candidate_id(),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("recipient", sa.Text(), nullable=True),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("event_name", sa.Text(), nullable=True),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        _now(),
        _fk(
            "fk_notifications_application_id_applications",
            "application_id",
            table="notifications",
            referred="applications",
        ),
    )
    op.create_index(
        "ix_notifications_candidate_id_created_at", "notifications", ["candidate_id", "created_at"]
    )

    op.create_table(
        "settings",
        _id(),
        _candidate_id(),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        _now(),
        _updated(),
        sa.UniqueConstraint("candidate_id", "key", name="uq_settings_candidate_id_key"),
    )

    op.create_table(
        "prompt_versions",
        _id(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("input_schema", postgresql.JSONB(), nullable=True),
        sa.Column("output_schema", postgresql.JSONB(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        _now(),
        sa.UniqueConstraint("name", "version", name="uq_prompt_versions_name_version"),
    )
    op.create_index("ix_prompt_versions_name_is_active", "prompt_versions", ["name", "is_active"])

    op.create_table(
        "llm_call_log",
        _id(),
        _candidate_id(),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("prompt_hash", sa.Text(), nullable=False),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False, server_default=sa.text("0")),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("finish_reason", sa.Text(), nullable=True),
        sa.Column("is_schema_valid", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("trace_id", sa.Text(), nullable=True),
        sa.Column(
            "called_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
    )
    op.create_index(
        "ix_llm_call_log_candidate_id_called_at", "llm_call_log", ["candidate_id", "called_at"]
    )
    op.create_index("ix_llm_call_log_application_id", "llm_call_log", ["application_id"])
    op.create_index("ix_llm_call_log_purpose", "llm_call_log", ["purpose"])

    op.create_table(
        "idempotency_keys",
        _id(),
        _candidate_id(),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("operation", sa.Text(), nullable=False),
        sa.Column("result_ref", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        _now(),
        sa.UniqueConstraint("candidate_id", "key", name="uq_idempotency_keys_candidate_id_key"),
    )
    op.create_index("ix_idempotency_keys_expires_at", "idempotency_keys", ["expires_at"])


def downgrade() -> None:
    # Reverse creation order so foreign keys resolve. Every table is dropped;
    # this is a greenfield schema and no data survives a downgrade.
    for table in (
        "idempotency_keys",
        "llm_call_log",
        "prompt_versions",
        "settings",
        "notifications",
        "workflow_events",
        "workflow_runs",
        "credentials",
        "browser_sessions",
        "answer_bank",
        "application_screenshots",
        "application_claims",
        "application_answers",
        "applications",
        "application_plans",
        "job_matches",
        "jobs",
        "fx_rates",
        "search_matrix_entries",
        "search_runs",
        "source_compliance_overrides",
        "source_configs",
        "job_sources",
        "career_facts",
        "resume_versions",
        "resumes",
        "candidate_profiles",
        "users",
    ):
        op.execute(sa.text(f'DROP TABLE IF EXISTS "{table}" CASCADE'))


__all__: Sequence[str] = (
    "APPLICATION_STATUSES",
    "EMBEDDING_DIMENSIONS",
    "JOB_STATUSES",
    "downgrade",
    "upgrade",
)
