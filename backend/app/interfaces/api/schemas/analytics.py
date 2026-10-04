"""Response models for the outcome analytics (spec §55).

Every number on this surface can be in one of two states, and they are
different types on the wire rather than the same zero:

* **measured** — `supported: true` with a real `count` / `value`, and
  `sample_size` saying how many rows were behind it;
* **unmeasured** — `supported: false` with `null`, and a `note` naming the
  schema-level reason.

A mean over zero rows is `null`, not `0`: nobody measured an average, so
there is no average to report. `sample_size` is published precisely so a
consumer can tell "no rows" (a real zero numerator over a real denominator)
from "nothing to measure" without guessing from the value.

Money keeps the jobs API's rule: an amount is a decimal **string** inside a
stated currency, never a float. The averages are grouped per currency rather
than converted, because converting needs an exchange rate and a rate nobody
looked up is the invention the spec forbids.
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field


class MeasuredCount(BaseModel):
    """One count, or a refusal to pretend there is one.

    `count` is `None` exactly when `supported` is `False`. `statuses` names the
    statuses that were counted when there was something to count, so a reader
    never has to guess which rows a number covers.
    """

    key: str
    count: int | None
    supported: bool
    statuses: list[str] = Field(default_factory=list)
    note: str | None = None


class MeasuredAverage(BaseModel):
    """One mean over the rows that carry it."""

    #: The column the mean reads, so the number is answerable.
    column: str
    #: `None` when no row carries the value. Never a fabricated `0`.
    value: float | None
    #: How many rows were behind `value`.
    sample_size: int
    supported: bool
    note: str | None = None


class MeasuredRate(BaseModel):
    """One ratio and the two counts it is made of.

    `denominator` is always published, including when it is `0`: a rate with
    no denominator is undefined, which is a different statement from a rate of
    zero. `value` is then `null` and `note` says why.
    """

    name: str
    value: float | None
    numerator: int | None
    denominator: int
    supported: bool
    note: str | None = None


class CurrencyAverage(BaseModel):
    """The average annual base salary inside one currency."""

    currency: str
    postings: int
    #: Decimal strings: a binary float cannot hold a currency amount.
    average_min_annual: str | None = None
    average_max_annual: str | None = None


class SalaryAverages(BaseModel):
    """Average salary, per currency, over the postings that stated one."""

    by_currency: list[CurrencyAverage] = Field(default_factory=list)
    #: Postings that carried a stated, normalizable salary.
    sample_size: int
    note: str | None = None


class OutcomeCounts(BaseModel):
    """The spec §55 counts: applications, responses, interviews, rejections, offers."""

    applications: MeasuredCount
    responses: MeasuredCount
    interviews: MeasuredCount
    rejections: MeasuredCount
    offers: MeasuredCount


class WeeklyOutcome(BaseModel):
    """One ISO week of outcomes."""

    #: e.g. `2026-W06`. Sorting on this string is chronological, which is why
    #: the buckets are emitted in that form rather than as bare dates.
    week: str
    week_start: date
    applications: int
    rejections: int
    #: The three rates a reader would expect here. Two of them are `null`
    #: because the schema cannot measure them, and `unmeasured_rates` names
    #: which, so a `null` is never ambiguous between the two reasons.
    response_rate: float | None = None
    interview_rate: float | None = None
    rejection_rate: float | None = None
    unmeasured_rates: list[str] = Field(default_factory=list)


class ResponseAnalytics(BaseModel):
    """Everything `GET /api/analytics/responses` reports."""

    outcomes: OutcomeCounts
    rates: list[MeasuredRate] = Field(default_factory=list)
    average_fit_score: MeasuredAverage
    average_salary: SalaryAverages
    timeline: list[WeeklyOutcome] = Field(default_factory=list)


__all__ = [
    "CurrencyAverage",
    "MeasuredAverage",
    "MeasuredCount",
    "MeasuredRate",
    "OutcomeCounts",
    "ResponseAnalytics",
    "SalaryAverages",
    "WeeklyOutcome",
]
