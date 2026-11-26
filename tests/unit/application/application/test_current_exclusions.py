"""Current normalized employer/domain exclusions dominate an old review decision."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from tests.unit.application.job.test_discovery import _raw_job

from app.application.application.policy import enforce_exclusions
from app.application.job.discovery import normalize_raw_job
from app.domain.common.clock import SequentialGenerator
from app.domain.common.errors import NeedsUserActionError
from app.domain.job_search.preferences import CompanyFilter, SearchPreferences

pytestmark = pytest.mark.unit


def test_company_alias_normalization_is_shared_with_discovery():
    job = normalize_raw_job(
        _raw_job(index=1, company="Example Inc."),
        id_generator=SequentialGenerator("job"),
    )
    with pytest.raises(NeedsUserActionError, match="employer"):
        enforce_exclusions(
            job,
            preferences=replace(
                SearchPreferences.defaults(),
                excluded_companies=CompanyFilter(names=("EXAMPLE",)),
            ),
            policy=None,
        )


@pytest.mark.parametrize(
    ("url", "excluded"),
    [
        ("https://careers.employer.test/role", True),
        ("https://employer.test/role", True),
        ("https://notemployer.test/role", False),
        ("https://employer.test.attacker.test/role", False),
    ],
)
def test_domain_exclusions_match_dns_boundaries(url, excluded):
    job = normalize_raw_job(_raw_job(index=1), id_generator=SequentialGenerator("job"))
    policy = SimpleNamespace(excluded_companies=(), excluded_domains=("employer.test",))
    if excluded:
        with pytest.raises(NeedsUserActionError, match="domain"):
            enforce_exclusions(
                replace(job, job_url=url),
                preferences=SearchPreferences.defaults(),
                policy=policy,
            )
    else:
        enforce_exclusions(
            replace(job, job_url=url),
            preferences=SearchPreferences.defaults(),
            policy=policy,
        )
