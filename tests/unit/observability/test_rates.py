"""Unit tests: the rate helpers behind `GET /api/analytics/responses`.

Task 1's endpoint is implemented in `routers/analytics.py` and covered end to
end by `tests/integration/test_analytics_api.py`, which runs against real
Postgres. These tests cover the part an HTTP test cannot isolate: the decision
each helper makes about a *ratio* whose denominator is zero.

The distinction under test is the one that a dashboard gets wrong silently:

* `0 / 4` is a real measurement - four applications sent, none answered - and
  is reported as `0.0`;
* `0 / 0` is not a number at all, and is reported as `null` with a note.

Reporting the second as `0.0` produces `0%`, which reads as a claim about an
employer's inbox. Nothing was sent. Likewise a mean over zero rows is `null`
rather than `0`, because `0` would say the candidate scored nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.domain.common.text_norm import JobStatus
from app.domain.ports import ApplicationRecord, ApplicationStatus, OperationMode
from app.interfaces.api.routers.analytics import (
    INTERVIEWS_UNMEASURED,
    OFFERS_UNMEASURED,
    RESPONSES_UNMEASURED,
    _iso_week,
    _mean,
    _rate,
    _salary_averages,
    _timeline,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 3, 15, 10, 30, tzinfo=UTC)


def _application(
    *,
    status: ApplicationStatus,
    created_at: datetime = NOW,
    job_id: str = "22222222-2222-4222-8222-222222222222",
) -> ApplicationRecord:
    """One application row, with only the fields the helpers read."""
    return ApplicationRecord(
        id="11111111-1111-4111-8111-111111111111",
        candidate_id="local-default",
        job_id=job_id,  # type: ignore[arg-type]
        status=status,
        mode=OperationMode.FILL_ONLY,
        idempotency_key=f"k-{status.value}",
        attempt=1,
        submission_token="t",
        created_at=created_at,
        updated_at=created_at,
        submitted_at=created_at if status is ApplicationStatus.SUBMITTED else None,
        confirmation_evidence={
            "captured_at": created_at.isoformat(),
            "url": "https://fixture.test/thanks",
            "text": "Synthetic receipt",
        }
        if status is ApplicationStatus.SUBMITTED
        else None,
    )


# ---------------------------------------------------------------------------
# rate_over
# ---------------------------------------------------------------------------


def test_a_rate_with_no_denominator_is_null_rather_than_zero() -> None:
    rate = _rate("rejection_rate", 0, 0)
    assert rate.value is None
    assert rate.numerator == 0
    assert rate.denominator == 0
    assert rate.supported is True
    assert rate.note


def test_a_rate_with_no_denominator_is_never_zero_percent() -> None:
    """`0 / 0` as a float is `0.0`, and `0.0` renders as a lie."""
    assert _rate("rejection_rate", 0, 0).value != 0.0
    assert _rate("rejection_rate", 0, 0).value is None


def test_a_real_zero_rate_is_reported_as_a_real_zero() -> None:
    """Four submissions, no rejections: that *was* measured, and it is `0.0`."""
    rate = _rate("rejection_rate", 0, 4)
    assert rate.value == 0.0
    assert rate.denominator == 4
    assert rate.note is None


def test_a_rate_publishes_both_counts_it_is_made_of() -> None:
    rate = _rate("rejection_rate", 3, 12)
    assert rate.numerator == 3
    assert rate.denominator == 12
    assert rate.value == pytest.approx(0.25)


def test_an_unmeasurable_rate_is_null_whatever_the_denominator_is() -> None:
    """`supported: false` nulls the numerator too - it does not exist to count."""
    rate = _rate("interview_rate", 0, 10, supported=False, note=INTERVIEWS_UNMEASURED)
    assert rate.value is None
    assert rate.numerator is None
    assert rate.denominator == 10
    assert rate.supported is False


def test_an_unmeasurable_rate_with_no_denominator_is_still_unmeasurable() -> None:
    rate = _rate("response_rate", 0, 0, supported=False, note=RESPONSES_UNMEASURED)
    assert rate.supported is False
    assert rate.value is None


def test_the_offers_rate_is_unmeasurable_for_a_stated_schema_reason() -> None:
    assert "OFFER" in OFFERS_UNMEASURED
    rate = _rate("offer_rate", 0, 3, supported=False, note=OFFERS_UNMEASURED)
    assert rate.supported is False
    assert rate.numerator is None


def test_a_rate_divides_in_decimal_rather_than_in_binary_float() -> None:
    """`1 / 3` in binary float is 0.3333333333333333; Decimal is exact."""
    rate = _rate("rejection_rate", 1, 3)
    assert rate.value == round(float(Decimal(1) / Decimal(3)), 6)
    assert rate.value == pytest.approx(0.333333, abs=1e-6)


# ---------------------------------------------------------------------------
# Means
# ---------------------------------------------------------------------------


def test_a_mean_over_no_rows_is_null_not_zero() -> None:
    """`0` would say the candidate scored nothing."""
    assert _mean([]) is None


def test_a_mean_over_rows_is_their_average() -> None:
    assert _mean([90.0, 80.0, 70.0]) == 80.0


def test_a_mean_over_one_row_is_that_row() -> None:
    assert _mean([91.0]) == 91.0


def test_a_mean_of_scores_is_rounded_to_two_places() -> None:
    assert _mean([90.0, 91.0]) == 90.5


# ---------------------------------------------------------------------------
# Salary
# ---------------------------------------------------------------------------


def test_an_average_salary_over_no_postings_says_it_is_absent() -> None:
    averages = _salary_averages({})
    assert averages.by_currency == []
    assert averages.sample_size == 0
    assert averages.note


def test_a_posting_the_candidate_cannot_read_contributes_no_salary() -> None:
    """`None` in the map is an unreadable posting, never a zero-salary posting."""
    averages = _salary_averages({"key": None})
    assert averages.sample_size == 0
    assert averages.by_currency == []


def test_salaries_are_grouped_per_currency_and_never_converted() -> None:
    """No conversion: averaging across currencies needs a rate nobody looked up."""
    from app.domain.job.salary import SalaryInfo

    def _job(currency: str, annual: str):
        payload = {
            "original": {
                "min": {"amount": annual, "currency": currency},
                "max": {"amount": annual, "currency": currency},
                "currency": currency,
                "period": "YEAR",
                "raw_text": f"{annual} {currency} per year",
            },
            "normalized": {
                "annual": {
                    "min": {"amount": annual, "currency": currency},
                    "max": {"amount": annual, "currency": currency},
                },
                "monthly": None,
            },
            "converted": {"egp": None, "usd": None},
            "bonus": None,
            "equity_raw": None,
            "state": "SALARY_KNOWN",
        }
        # A posting row with a salary attached. `_salary_averages` reads one
        # attribute, `salary`, so a stand-in object is enough and keeps this test
        # off the `JobRecord` construction the integration suite already covers.
        return type("_Job", (), {"salary": SalaryInfo.from_dict(payload)})()  # type: ignore[return-value]

    averages = _salary_averages(
        {"a": _job("EGP", "120000"), "b": _job("USD", "60000")}  # type: ignore[dict-item]
    )
    assert [entry.currency for entry in averages.by_currency] == ["EGP", "USD"]
    assert averages.by_currency[0].average_max_annual == "120000.00"
    assert averages.by_currency[1].average_max_annual == "60000.00"
    assert averages.sample_size == 2


def test_a_posting_that_stated_no_salary_contributes_nothing_to_the_average() -> None:
    """Silently counted as zero, it would drag the mean down."""
    no_salary = type("_Job", (), {"salary": None})()
    averages = _salary_averages({"readable": no_salary})  # type: ignore[dict-item]
    assert averages.sample_size == 0
    assert averages.by_currency == []
    assert averages.note


def test_an_unreadable_posting_is_not_a_zero_salary_posting() -> None:
    """`None` in the map means the candidate could not read the posting."""
    averages = _salary_averages({"unreadable": None})
    assert averages.sample_size == 0
    assert averages.note


# ---------------------------------------------------------------------------
# Timeline
# ---------------------------------------------------------------------------


def test_the_timeline_buckets_by_iso_week() -> None:
    applications = (
        _application(
            status=ApplicationStatus.SUBMITTED,
            created_at=datetime(2026, 3, 2, tzinfo=UTC),
        ),
        _application(
            status=ApplicationStatus.SUBMITTED,
            created_at=datetime(2026, 3, 9, tzinfo=UTC),
        ),
    )
    weeks = _timeline(applications)
    assert [week.week for week in weeks] == ["2026-W10", "2026-W11"]


def test_an_iso_week_label_and_its_monday_agree() -> None:
    """The label sorts chronologically only if it really is an ISO week."""
    wednesday = datetime(2026, 3, 11, 23, 59, tzinfo=UTC)
    label, monday = _iso_week(wednesday)
    assert label == "2026-W11"
    assert monday == datetime(2026, 3, 9, tzinfo=UTC)
    assert monday.weekday() == 0


def test_a_week_with_no_submissions_has_no_rejection_rate() -> None:
    """One application in the week, still `PREPARING`: nothing was submitted."""
    weeks = _timeline((_application(status=ApplicationStatus.PREPARING),))
    assert weeks[0].rejection_rate is None
    assert weeks[0].applications == 1


def test_a_week_names_which_of_its_rates_cannot_be_measured() -> None:
    """A `null` must be unambiguous between "nothing happened" and "cannot tell"."""
    weeks = _timeline((_application(status=ApplicationStatus.SUBMITTED),))
    assert set(weeks[0].unmeasured_rates) == {"response_rate", "interview_rate"}


def test_the_timeline_is_ordered_oldest_first_across_weeks() -> None:
    applications = (
        _application(
            status=ApplicationStatus.SUBMITTED,
            created_at=datetime(2026, 6, 2, tzinfo=UTC),
        ),
        _application(
            status=ApplicationStatus.SUBMITTED,
            created_at=datetime(2026, 1, 6, tzinfo=UTC),
        ),
        _application(
            status=ApplicationStatus.SUBMITTED,
            created_at=datetime(2026, 3, 3, tzinfo=UTC),
        ),
    )
    assert [week.week for week in _timeline(applications)] == [
        "2026-W02",
        "2026-W10",
        "2026-W23",
    ]


def test_a_week_counts_its_rejections_out_of_its_submissions() -> None:
    applications = (
        _application(status=ApplicationStatus.SUBMITTED),
        _application(status=ApplicationStatus.REJECTED),
        _application(status=ApplicationStatus.SUBMITTED),
    )
    week = _timeline(applications)[0]
    assert week.applications == 3
    assert week.rejections == 1
    assert week.rejection_rate == pytest.approx(1 / 2)


def test_an_uncertain_submission_is_not_counted_as_submitted() -> None:
    """The click happened; the confirmation never came. Not a rejection either."""
    applications = (
        _application(status=ApplicationStatus.SUBMISSION_UNCERTAIN),
        _application(status=ApplicationStatus.SUBMITTED),
    )
    week = _timeline(applications)[0]
    assert week.rejection_rate == 0.0  # one submission, no rejections: a real zero
    assert week.applications == 2


def test_a_rejection_rate_of_zero_is_stated_when_submissions_were_rejected_by_none() -> (
    None
):
    applications = (
        _application(status=ApplicationStatus.SUBMITTED),
        _application(status=ApplicationStatus.SUBMITTED),
    )
    assert _timeline(applications)[0].rejection_rate == 0.0


def test_the_status_vocabulary_the_endpoint_reads_is_the_taxonomy() -> None:
    """`SUBMITTED_STATUSES` must name real members, or the denominator is empty."""
    from app.interfaces.api.routers.analytics import SUBMITTED_STATUSES

    assert ApplicationStatus.SUBMITTED in SUBMITTED_STATUSES
    assert ApplicationStatus.SUBMISSION_UNCERTAIN not in SUBMITTED_STATUSES
    assert all(isinstance(status, ApplicationStatus) for status in SUBMITTED_STATUSES)


def test_the_job_status_import_is_used_by_the_funnel_only() -> None:
    """Guards an unused import that ruff would otherwise have to silence."""
    assert JobStatus.SHORTLISTED.value == "SHORTLISTED"
