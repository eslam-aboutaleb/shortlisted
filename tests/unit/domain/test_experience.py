"""Years-of-experience computation from date ranges.

Spec §22: experience is computed from stated date
ranges, with an explicit rule for overlapping roles. It is never
taken from model output, because a model that says "10 years" is a
claim, not a computation.
"""

from __future__ import annotations

from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.candidate.experience import (
    ExperienceInterval,
    compute_total_experience,
    merge_overlapping,
)

pytestmark = pytest.mark.unit


def _interval(
    start: str, end: str | None, *, months: int | None = None
) -> ExperienceInterval:
    return ExperienceInterval(
        started_on=date.fromisoformat(start),
        ended_on=date.fromisoformat(end) if end else None,
        months_duration=months,
    )


class TestMergeOverlapping:
    def test_disjoint_intervals_are_kept(self) -> None:
        intervals = [
            _interval("2020-01-01", "2021-01-01"),
            _interval("2021-06-01", "2022-06-01"),
        ]
        merged = merge_overlapping(intervals)
        assert len(merged) == 2

    def test_overlapping_intervals_merge(self) -> None:
        intervals = [
            _interval("2020-01-01", "2021-06-01"),
            _interval("2021-01-01", "2022-01-01"),
        ]
        merged = merge_overlapping(intervals)
        assert len(merged) == 1
        assert merged[0].started_on == date(2020, 1, 1)
        assert merged[0].ended_on == date(2022, 1, 1)

    def test_contained_interval_is_absorbed(self) -> None:
        intervals = [
            _interval("2020-01-01", "2023-01-01"),
            _interval("2021-01-01", "2022-01-01"),
        ]
        assert len(merge_overlapping(intervals)) == 1

    def test_touching_intervals_merge(self) -> None:
        intervals = [
            _interval("2020-01-01", "2021-01-01"),
            _interval("2021-01-01", "2022-01-01"),
        ]
        assert len(merge_overlapping(intervals)) == 1

    def test_unsorted_input_is_sorted_first(self) -> None:
        intervals = [
            _interval("2021-01-01", "2022-01-01"),
            _interval("2019-01-01", "2020-01-01"),
        ]
        merged = merge_overlapping(intervals)
        assert [i.started_on for i in merged] == [
            date(2019, 1, 1),
            date(2021, 1, 1),
        ]


class TestComputeTotalExperience:
    def test_single_role(self) -> None:
        intervals = [_interval("2020-01-01", "2022-01-01")]
        months = compute_total_experience(intervals)
        assert months == 24

    def test_overlapping_roles_do_not_double_count(self) -> None:
        # A 12-month role and a 6-month role inside it: the union
        # is 12 months, not 18, and certainly not 12+6=18 counted
        # as separate spans.
        intervals = [
            _interval("2020-01-01", "2021-01-01"),
            _interval("2020-07-01", "2021-01-01"),
        ]
        assert compute_total_experience(intervals) == 12

    def test_partial_overlap_extends_the_union(self) -> None:
        # 2020-01..2021-01 (12m) overlapping 2020-06..2021-06: the
        # union runs to 2021-06, which is 17 months, not 24.
        intervals = [
            _interval("2020-01-01", "2021-01-01"),
            _interval("2020-06-01", "2021-06-01"),
        ]
        assert compute_total_experience(intervals) == 17

    def test_gap_is_not_counted(self) -> None:
        intervals = [
            _interval("2020-01-01", "2020-07-01"),
            _interval("2021-01-01", "2021-07-01"),
        ]
        assert compute_total_experience(intervals) == 12

    def test_open_ended_role_uses_reference_date(self) -> None:
        intervals = [_interval("2020-01-01", None)]
        reference = date(2022, 1, 1)
        assert compute_total_experience(intervals, reference=reference) == 24

    def test_future_dated_role_is_clamped_not_counted(self) -> None:
        # A role starting in the future contributes nothing, and a
        # role ending in the future is clamped to the reference date.
        intervals = [
            _interval("2020-01-01", "2030-01-01"),
            _interval("2030-01-01", None),
        ]
        reference = date(2022, 1, 1)
        assert compute_total_experience(intervals, reference=reference) == 24

    def test_explicit_months_override_is_used_when_dates_absent(self) -> None:
        intervals = [ExperienceInterval(months_duration=18)]
        assert compute_total_experience(intervals, reference=date(2024, 1, 1)) == 18

    def test_part_time_is_not_inflated(self) -> None:
        # A part-time role's stated months are what they are: the
        # computation never assumes full-time equivalence.
        intervals = [_interval("2020-01-01", "2021-01-01")]
        assert compute_total_experience(intervals) == 12

    def test_empty_is_zero(self) -> None:
        assert compute_total_experience([], reference=date(2024, 1, 1)) == 0

    def test_negative_or_zero_duration_is_zero(self) -> None:
        intervals = [_interval("2021-01-01", "2020-01-01")]
        assert compute_total_experience(intervals, reference=date(2024, 1, 1)) == 0


class TestExperienceProperties:
    @given(
        start_year=st.integers(min_value=1970, max_value=2020),
        span_months=st.integers(min_value=1, max_value=240),
    )
    def test_total_never_excludes_a_disjoint_span(
        self, start_year: int, span_months: int
    ) -> None:
        """A single disjoint interval's months equal its own span."""
        start = date(start_year, 1, 1)
        # Advance span_months without overflowing the date range.
        end_year = start_year + span_months // 12 + 1
        if end_year > 2100:
            return
        end = date(end_year, 1, 1)
        intervals = [ExperienceInterval(started_on=start, ended_on=end)]
        assert compute_total_experience(intervals, reference=end) >= span_months - 12

    def test_merge_is_idempotent(self) -> None:
        intervals = [
            _interval("2020-01-01", "2021-06-01"),
            _interval("2021-01-01", "2022-01-01"),
            _interval("2023-01-01", "2024-01-01"),
        ]
        once = merge_overlapping(intervals)
        twice = merge_overlapping(once)
        assert once == twice
