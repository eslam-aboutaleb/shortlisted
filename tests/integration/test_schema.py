"""Schema and constraint integration tests.

These run against a real PostgreSQL 16 + pgvector. They exist because the
invariants below cannot be checked in a unit test: they are enforced by
Postgres, and a unit test that asserted them would only be asserting the
model's own definition back to itself.

The migration is applied twice on purpose. A migration that is not idempotent
against a partially-migrated database is a production incident waiting for a
retry.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from app.config.settings import Settings

RUN_ID = uuid.uuid4().hex[:8]

pytestmark = [pytest.mark.integration, pytest.mark.slow]


@pytest.fixture(scope="module")
def migrated_db(settings: Settings) -> Iterator[str]:
    """Apply migrations through the real Alembic CLI, twice.

    Uses a subprocess rather than `command.upgrade()` in-process: `env.py` calls
    `asyncio.run()`, which cannot be nested inside pytest-asyncio's running
    loop. Going through the CLI also exercises the exact path `make migrate` and
    CI use, so a broken `alembic.ini` or `env.py` fails here too.

    Running it twice asserts idempotency: a migration that is not idempotent
    against a partially-migrated database is a production incident waiting for
    a retry.
    """
    import subprocess
    import sys
    from pathlib import Path

    backend = Path(__file__).resolve().parents[2] / "backend"
    for attempt in (1, 2):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=backend,
            capture_output=True,
            text=True,
            env={**os.environ, "APP_ENVIRONMENT": "test"},
        )
        assert result.returncode == 0, (
            f"alembic upgrade failed on attempt {attempt}:\n{result.stderr[-2000:]}"
        )
    yield settings.database.url


@pytest.fixture
async def migrated(
    migrated_db: str, settings: Settings
) -> AsyncIterator[AsyncConnection]:
    """A connection to the migrated database."""
    from app.infrastructure.db.engine import build_engine

    engine = build_engine(settings, dsn=migrated_db)
    try:
        async with engine.connect() as conn:
            yield conn
    finally:
        await engine.dispose()


async def _tables(conn: AsyncConnection) -> set[str]:
    result = await conn.execute(
        sa.text(
            "select table_name from information_schema.tables where table_schema = current_schema()"
        )
    )
    return set(result.scalars().all())


async def _index_names(conn: AsyncConnection) -> set[str]:
    result = await conn.execute(
        sa.text("select indexname from pg_indexes where schemaname = current_schema()")
    )
    return set(result.scalars().all())


async def _constraint_names(conn: AsyncConnection, kind: str) -> set[str]:
    result = await conn.execute(
        sa.text(
            "select c.conname from pg_constraint c "
            "join pg_namespace n on n.oid = c.connamespace "
            "where n.nspname = current_schema() and c.contype::text = :kind"
        ),
        {"kind": kind},
    )
    return set(result.scalars().all())


async def test_all_phase1_tables_exist(migrated: AsyncConnection) -> None:
    tables = await _tables(migrated)
    expected = {
        "users",
        "candidate_profiles",
        "career_facts",
        "resumes",
        "resume_versions",
        "job_sources",
        "source_configs",
        "source_compliance_overrides",
        "search_runs",
        "search_matrix_entries",
        "jobs",
        "job_matches",
        "fx_rates",
        "application_plans",
        "applications",
        "application_answers",
        "application_claims",
        "application_screenshots",
        "answer_bank",
        "browser_sessions",
        "credentials",
        "workflow_runs",
        "workflow_events",
        "notifications",
        "settings",
        "prompt_versions",
        "llm_call_log",
        "idempotency_keys",
    }
    assert expected <= tables, f"missing tables: {sorted(expected - tables)}"


async def test_extensions_installed(migrated: AsyncConnection) -> None:
    result = await migrated.execute(sa.text("select extname from pg_extension"))
    assert {"vector", "pgcrypto", "pg_trgm"} <= set(result.scalars().all())


async def test_required_indexes_exist(migrated: AsyncConnection) -> None:
    indexes = await _index_names(migrated)
    required = {
        # dedup
        "uq_jobs_candidate_id_fingerprint",
        "ix_jobs_company_normalized",
        "ix_jobs_posted_at",
        "ix_jobs_status",
        # applications
        "ix_applications_job_id",
        "ix_applications_status",
        "uq_applications_candidate_id_idempotency_key",
        # retrieval
        "ix_career_facts_search_vector",
        "ix_jobs_search_vector",
        "ix_jobs_embedding_hnsw",
        "ix_application_answers_application_id",
        "ix_answer_bank_candidate_id_category",
        "ix_answer_bank_embedding_hnsw",
        # credentials must not be duplicated per host
        "uq_credentials_candidate_id_ats_host_username",
    }
    assert required <= indexes, f"missing indexes: {sorted(required - indexes)}"


async def test_application_status_check_constraint_is_named_and_enforced(
    migrated: AsyncConnection,
) -> None:
    """The status vocabulary is enforced by Postgres, not only by Python."""

    checks = await _constraint_names(migrated, "c")
    assert "ck_applications_status" in checks

    job_id = await _insert_job(migrated, f"fp_status_check_{RUN_ID}")
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError) as exc:
        await migrated.execute(
            sa.text(
                "insert into applications (candidate_id, job_id, status, idempotency_key) "
                "values ('c', :job, 'NOT_A_REAL_STATUS', 'k_bad')"
            ),
            {"job": job_id},
        )
    assert "ck_applications_status" in str(exc.value)


async def test_status_vocabulary_matches_the_domain(migrated: AsyncConnection) -> None:
    """The migration's copy of the vocabulary must equal the domain enum.

    A drifted CHECK constraint would silently accept states the state machine
    can never reach, or reject states it can.
    """
    from app.domain.ports import ApplicationStatus
    from app.infrastructure.db.migrations.versions.v0002_phase1_schema import (
        APPLICATION_STATUSES,
    )

    assert set(APPLICATION_STATUSES) == {s.value for s in ApplicationStatus}


async def test_duplicate_fingerprint_is_rejected_per_candidate(
    migrated: AsyncConnection,
) -> None:
    """The dedup guarantee, enforced by the database."""
    from sqlalchemy.exc import IntegrityError

    await _insert_job(migrated, f"fp_dedupe_{RUN_ID}")
    with pytest.raises(IntegrityError) as exc:
        await _insert_job(migrated, f"fp_dedupe_{RUN_ID}")
    assert "uq_jobs_candidate_id_fingerprint" in str(exc.value)


async def test_same_fingerprint_allowed_for_a_different_candidate(
    migrated: AsyncConnection,
) -> None:
    """Tenancy is per candidate, so the key is not globally unique."""
    await _insert_job(migrated, f"fp_shared_{RUN_ID}", candidate="c1")
    await _insert_job(migrated, f"fp_shared_{RUN_ID}", candidate="c2")
    result = await migrated.execute(
        sa.text("select count(*) from jobs where fingerprint = :fp"),
        {"fp": f"fp_shared_{RUN_ID}"},
    )
    assert result.scalar_one() == 2


async def test_duplicate_idempotency_key_is_rejected(migrated: AsyncConnection) -> None:
    """A second application to the same job cannot be created silently."""
    from sqlalchemy.exc import IntegrityError

    job_id = await _insert_job(migrated, f"fp_idem_{RUN_ID}")
    await migrated.execute(
        sa.text(
            "insert into applications (candidate_id, job_id, idempotency_key) "
            "values ('c', :job, 'idem_1')"
        ),
        {"job": job_id},
    )
    with pytest.raises(IntegrityError) as exc:
        await migrated.execute(
            sa.text(
                "insert into applications (candidate_id, job_id, idempotency_key) "
                "values ('c', :job, 'idem_1')"
            ),
            {"job": job_id},
        )
    assert "uq_applications_candidate_id_idempotency_key" in str(exc.value)


async def test_defaults_encode_the_safe_defaults(migrated: AsyncConnection) -> None:
    """A row created without explicit values must still be safe."""
    job_id = await _insert_job(migrated, f"fp_defaults_{RUN_ID}")
    await migrated.execute(
        sa.text(
            "insert into applications (candidate_id, job_id, idempotency_key) "
            "values ('c', :job, 'defaults_1')"
        ),
        {"job": job_id},
    )
    row = (
        await migrated.execute(
            sa.text(
                "select mode, attempt, submission_token, status from applications "
                "where idempotency_key = 'defaults_1'"
            )
        )
    ).one()
    # Autonomous submission does not exist: PREPARE_ONLY is the default.
    assert row.mode == "PREPARE_ONLY"
    assert row.attempt == 1
    assert row.status == "DISCOVERED"
    # The compare-and-set token is present without the caller supplying one.
    assert len(row.submission_token) == 36


async def test_unknown_salary_is_the_default_not_a_guess(
    migrated: AsyncConnection,
) -> None:
    await _insert_job(migrated, f"fp_salary_{RUN_ID}")
    result = await migrated.execute(
        sa.text("select salary_state, salary_min from jobs where fingerprint = :fp"),
        {"fp": f"fp_salary_{RUN_ID}"},
    )
    state, salary_min = result.one()
    # No invented conversion: an unparsed salary stays UNKNOWN with no figure.
    assert state == "SALARY_UNKNOWN"
    assert salary_min is None


async def test_fx_rates_keep_their_provenance(migrated: AsyncConnection) -> None:
    await migrated.execute(
        sa.text(
            "insert into fx_rates (base, quote, rate, rate_timestamp, fetched_at, source) "
            "values ('USD','EGP', 48.5, now(), now(), 'frankfurter')"
        )
    )
    result = await migrated.execute(
        sa.text("select rate, rate_timestamp, source from fx_rates where base = 'USD'")
    )
    rate, timestamp, source = result.one()
    assert float(rate) == pytest.approx(48.5)
    assert isinstance(timestamp, datetime)
    assert source == "frankfurter"


async def test_credentials_have_no_plaintext_column(migrated: AsyncConnection) -> None:
    """There must be no column that could hold an unencrypted secret."""
    result = await migrated.execute(
        sa.text(
            "select column_name from information_schema.columns "
            "where table_name = 'credentials' and table_schema = current_schema()"
        )
    )
    columns = set(result.scalars().all())
    assert "secret_envelope" in columns
    assert not (columns & {"password", "secret", "token", "username_password"})


async def test_career_facts_generated_tsvector(migrated: AsyncConnection) -> None:
    """Keyword retrieval relies on a stored generated vector."""
    await migrated.execute(
        sa.text(
            "insert into career_facts (candidate_id, category, title, organization, description) "
            "values ('c','experience','Senior Backend Engineer','Acme','Built distributed systems')"
        )
    )
    result = await migrated.execute(
        sa.text(
            "select search_vector from career_facts where title = 'Senior Backend Engineer'"
        )
    )
    vector = result.scalar_one()
    assert vector is not None
    # Postgres stems: "engineer" is stored as the lexeme "engin".
    assert "engin" in str(vector).lower()


async def test_illegal_status_update_is_possible_but_transitions_are_governed_in_python(
    migrated: AsyncConnection,
) -> None:
    """The CHECK constraint validates the *value*, not the *transition*.

    Postgres cannot express a transition table, so it accepts any valid status
    as a direct update. That is exactly why `ApplicationStateMachine` is the
    only writer of this column; the domain test asserts the
    transition rules, and this test asserts the value vocabulary.
    """
    job_id = await _insert_job(migrated, f"fp_transition_{RUN_ID}")
    await migrated.execute(
        sa.text(
            "insert into applications (candidate_id, job_id, idempotency_key) "
            "values ('c', :job, 't1')"
        ),
        {"job": job_id},
    )
    await migrated.execute(
        sa.text("update applications set status='SUBMITTED' where idempotency_key='t1'")
    )
    result = await migrated.execute(
        sa.text("select status from applications where idempotency_key='t1'")
    )
    assert result.scalar_one() == "SUBMITTED"


async def test_submission_compare_and_set_prevents_double_submit(
    migrated: AsyncConnection,
) -> None:
    """The repository's compare-and-set, exercised against the real database."""
    job_id = await _insert_job(migrated, f"fp_cas_{RUN_ID}")
    await migrated.execute(
        sa.text(
            "insert into applications (candidate_id, job_id, idempotency_key, status) "
            "values ('c', :job, 'cas_1', 'READY_FOR_REVIEW')"
        ),
        {"job": job_id},
    )
    token = (
        await migrated.execute(
            sa.text(
                "select submission_token from applications where idempotency_key='cas_1'"
            )
        )
    ).scalar_one()

    cas = sa.text(
        "update applications set status='SUBMITTED', submitted_at=now() "
        "where idempotency_key='cas_1' and status='READY_FOR_REVIEW' "
        "and submission_token=:token"
    )
    first = await migrated.execute(cas, {"token": token})
    assert first.rowcount == 1
    # Second attempt: zero rows, because the row is no longer READY_FOR_REVIEW.
    second = await migrated.execute(cas, {"token": token})
    assert second.rowcount == 0


async def _insert_job(
    conn: AsyncConnection, fingerprint: str, *, candidate: str = "c"
) -> uuid.UUID:
    result = await conn.execute(
        sa.text(
            "insert into jobs (candidate_id, fingerprint, source, external_id, url, title, "
            "company, company_normalized, description_text, posted_at) "
            "values (:cand, :fp, 'test', :ext, 'http://example.test/job', 'Engineer', "
            "'Acme', 'acme', 'description', now()) returning id"
        ),
        {
            "cand": candidate,
            "fp": fingerprint,
            "ext": f"ext_{fingerprint}_{uuid.uuid4().hex[:6]}",
        },
    )
    return result.scalar_one()
