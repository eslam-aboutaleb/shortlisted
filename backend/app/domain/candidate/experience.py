"""Years-of-experience computation.

The number of years a candidate has done something is a
computation over stated date ranges, never a number a model
asserts. Two rules keep it honest:

* **Overlaps do not double-count.** Two concurrent roles for
  a year is one year of experience, not two.
* **The future is clamped.** A role "ending" in 2040 is a
  data-entry error or an open-ended role; either way it
  cannot count experience that has not happened yet.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum

from app.domain.common.text_norm import Seniority


def _today() -> date:
    """The wall-clock date, through the one permitted call site."""
    return datetime.now(UTC).date()


class ExperienceLevel(StrEnum):
    """Seniority band of a role, matching `text_norm.Seniority`.

    The members and their ordering mirror `Seniority` exactly, so a
    role classified by title (`detect_seniority`) converts to an
    `ExperienceLevel` without a second mapping table. `UNKNOWN` is
    kept for the same reason `Seniority` keeps it: a role we could
    not classify must not pass a seniority filter on a guess.
    """

    INTERN = "INTERN"
    ENTRY = "ENTRY"
    JUNIOR = "JUNIOR"
    MID = "MID"
    SENIOR = "SENIOR"
    STAFF = "STAFF"
    PRINCIPAL = "PRINCIPAL"
    LEAD = "LEAD"
    DIRECTOR = "DIRECTOR"
    EXECUTIVE = "EXECUTIVE"
    UNKNOWN = "UNKNOWN"

    @property
    def rank(self) -> int:
        return _EXPERIENCE_LEVEL_RANK[self]

    @classmethod
    def from_seniority(cls, seniority: Seniority) -> ExperienceLevel:
        """Convert a detected `Seniority` band, one for one."""
        return cls[seniority.name]


_EXPERIENCE_LEVEL_RANK: dict[ExperienceLevel, int] = {
    ExperienceLevel.INTERN: 0,
    ExperienceLevel.ENTRY: 1,
    ExperienceLevel.JUNIOR: 2,
    ExperienceLevel.MID: 3,
    ExperienceLevel.SENIOR: 4,
    ExperienceLevel.LEAD: 5,
    ExperienceLevel.STAFF: 6,
    ExperienceLevel.PRINCIPAL: 7,
    ExperienceLevel.DIRECTOR: 8,
    ExperienceLevel.EXECUTIVE: 9,
    ExperienceLevel.UNKNOWN: -1,
}


@dataclass(frozen=True, slots=True)
class ExperienceInterval:
    """One dated span of experience.

    Either `started_on`/`ended_on` or `months_duration` is
    supplied. An open-ended role has `ended_on=None`.
    """

    started_on: date | None = None
    ended_on: date | None = None
    months_duration: int | None = None

    def __post_init__(self) -> None:
        if (
            self.started_on is not None
            and self.ended_on is not None
            and self.ended_on < self.started_on
        ):
            # A reversed range is a data error. It is
            # clamped to zero by the computation rather
            # than raising, because one bad role in a CV
            # must not fail the whole profile.
            object.__setattr__(self, "ended_on", self.started_on)

    @property
    def is_open_ended(self) -> bool:
        return self.started_on is not None and self.ended_on is None


def merge_overlapping(
    intervals: list[ExperienceInterval],
) -> list[ExperienceInterval]:
    """Merge overlapping and touching intervals.

    Pure and total: the union of the input spans, as a sorted
    list of disjoint intervals. Idempotent, so re-running it on
    its own output changes nothing.
    """
    dated = sorted(
        (i for i in intervals if i.started_on is not None),
        key=lambda i: (i.started_on, i.ended_on or date.max),
    )
    merged: list[ExperienceInterval] = []
    for interval in dated:
        start = interval.started_on
        assert start is not None  # narrowed by the filter above
        end = interval.ended_on
        if merged:
            last = merged[-1]
            last_start = last.started_on
            last_end = last.ended_on
            assert last_start is not None
            if last_end is None:
                # The running interval is open-ended; it already
                # covers everything after it.
                continue
            # Overlap or touching: the current interval starts
            # before (or exactly when) the last one ends.
            if start <= last_end:
                new_end = end if end is not None else None
                if new_end is None or new_end > last_end:
                    merged[-1] = ExperienceInterval(started_on=last_start, ended_on=new_end)
                continue
        merged.append(interval)
    return merged


def _months_between(start: date, end: date) -> int:
    """Whole months from `start` to `end`, floored at zero."""
    if end <= start:
        return 0
    return (end.year - start.year) * 12 + (end.month - start.month)


def compute_total_experience(
    intervals: list[ExperienceInterval],
    *,
    reference: date | None = None,
) -> int:
    """Total months of experience, overlaps counted once.

    `reference` is "today" for open-ended roles and the clamp
    for future-dated ones. It is injected, never read from the
    clock, so the computation is reproducible.
    """
    today = reference or _today()

    # Intervals with explicit months but no dates are summed
    # directly: they are already durations, not spans.
    months_only = [
        i.months_duration
        for i in intervals
        if i.started_on is None and i.months_duration is not None
    ]

    dated = [i for i in intervals if i.started_on is not None]
    merged = merge_overlapping(dated)

    total = sum(months_only)
    for interval in merged:
        start = interval.started_on
        assert start is not None
        end = interval.ended_on if interval.ended_on is not None else today
        # Clamp the future: experience after `today` has not
        # happened and must not be counted.
        end = min(end, today)
        if start > today:
            # A role that has not started yet contributes nothing.
            continue
        total += _months_between(start, end)
    return max(0, total)


__all__ = [
    "ExperienceInterval",
    "ExperienceLevel",
    "compute_total_experience",
    "merge_overlapping",
]
