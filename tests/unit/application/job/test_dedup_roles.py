"""The same role on two sources is one job, and the employer's own copy wins."""

from __future__ import annotations

import pytest

from app.application.job.dedup import dedup
from app.domain.common.ids import JobId
from app.domain.job.canonical_keys import canonical_role_key, source_rank
from app.domain.job.job import Job, RemoteType

pytestmark = pytest.mark.unit


def _job(
    n: str,
    source: str,
    title: str,
    *,
    company: str = "Acme GmbH",
    place: str = "Berlin",
    remote: RemoteType = RemoteType.REMOTE,
) -> Job:
    return Job(
        id=JobId(n),
        source=source,
        source_job_id=n,
        title=title,
        company=company,
        company_normalized=company.lower(),
        location=(place,),
        remote_type=remote,
        job_url=f"https://{source}.example/{n}",
        fingerprint=f"fp-{n}",
    )


def test_role_key_ignores_gender_tags_suffixes_and_case_but_not_place_or_mode() -> None:
    base = canonical_role_key("Acme GmbH", "Senior Python Engineer (m/f/d)", "REMOTE", "Berlin")
    assert base == canonical_role_key(
        "ACME", "senior python engineer (all genders)", "remote", "berlin"
    )
    assert base != canonical_role_key("Acme", "Senior Python Engineer", "REMOTE", "Munich")
    assert base != canonical_role_key("Acme", "Senior Python Engineer", "ONSITE", "Berlin")
    assert base != canonical_role_key("Other", "Senior Python Engineer", "REMOTE", "Berlin")


def test_sources_rank_the_employers_board_first() -> None:
    assert source_rank("Greenhouse") == 0 < source_rank("breezy") < source_rank("remoteok")
    assert source_rank("remotive") < source_rank("arbeitnow") < source_rank("adzuna")


def test_the_employers_copy_replaces_an_aggregators_copy_in_place() -> None:
    aggregator = _job("1", "arbeitnow", "Python Engineer (m/f/d)")
    other = _job("2", "lever", "Data Scientist", company="Beta")
    direct = _job("3", "greenhouse", "Python Engineer")
    result = dedup([aggregator, other, direct])
    assert [j.id for j in result.unique] == ["3", "2"]
    (dropped,) = result.exact_duplicates
    assert (dropped.kept.id, dropped.dropped.id) == ("3", "1")


def test_one_source_twice_stays_apart_and_equal_rank_keeps_the_first() -> None:
    first = _job("1", "lever", "Python Engineer")
    again = _job("2", "lever", "Python Engineer")
    assert [j.id for j in dedup([first, again]).unique] == ["1", "2"]
    a = _job("3", "greenhouse", "Python Engineer")
    b = _job("4", "lever", "Python Engineer")
    result = dedup([a, b])
    assert [j.id for j in result.unique] == ["3"]
    assert result.exact_duplicates[0].dropped.id == "4"


def test_a_different_place_is_a_different_role() -> None:
    here = _job("1", "lever", "Python Engineer")
    there = _job("2", "greenhouse", "Python Engineer", place="Cairo")
    assert [j.id for j in dedup([here, there]).unique] == ["1", "2"]
