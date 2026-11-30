"""Every country the policy accepts has a name a search box understands.

The eligibility policy and the country table are two lists of the same
standard, so they have to agree: a country the policy accepts but the table
cannot name would silently search everywhere, and a name with no code would be
dead weight. `EG` means nothing to a job board; `Egypt` does.
"""

from __future__ import annotations

import pytest

from app.domain.job.country_names import COUNTRY_NAMES, country_name
from app.domain.job.remote_eligibility import ISO_COUNTRIES

pytestmark = pytest.mark.unit


def test_every_accepted_country_has_a_name() -> None:
    missing = sorted(set(ISO_COUNTRIES) - set(COUNTRY_NAMES))
    assert missing == []


def test_the_table_names_no_country_the_policy_does_not_accept() -> None:
    extra = sorted(set(COUNTRY_NAMES) - set(ISO_COUNTRIES))
    assert extra == []


def test_every_name_is_present_and_human() -> None:
    assert all(name.strip() for name in COUNTRY_NAMES.values())
    assert all(name == name.strip() for name in COUNTRY_NAMES.values())
    # A search box takes a place, not a code or a two-letter stand-in.
    assert all(len(name) > 2 and not name.isupper() for name in COUNTRY_NAMES.values())


def test_a_code_becomes_its_name() -> None:
    assert country_name("EG") == "Egypt"
    assert country_name("DE") == "Germany"


def test_a_code_is_read_without_regard_to_case_or_padding() -> None:
    assert country_name(" eg ") == "Egypt"


@pytest.mark.parametrize("code", [None, "", "   ", "ZZ", "Egypt"])
def test_something_that_is_not_a_code_names_no_country(code: str | None) -> None:
    assert country_name(code) is None
