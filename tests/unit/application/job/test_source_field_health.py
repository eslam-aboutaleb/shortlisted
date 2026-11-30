from __future__ import annotations

from datetime import UTC, datetime

from app.application.job.discovery import normalize_raw_job
from app.application.job.source_health import field_problems, observed_source_health
from app.domain.common.clock import SequentialGenerator
from app.domain.ports import RawJob

_IDS = SequentialGenerator("job")


def make(index: int, **over: object):
    values: dict[str, object] = {
        "source": "lever",
        "external_id": str(index),
        "url": f"https://jobs.lever.co/acme/{index}",
        "title": "Python Engineer",
        "description_html": "<p>Build things.</p>",
        "company_raw": "Acme",
    }
    values.update(over)
    return normalize_raw_job(RawJob(**values), id_generator=_IDS)  # type: ignore[arg-type]


def test_a_healthy_source_has_no_field_problems() -> None:
    assert field_problems([make(i) for i in range(4)]) == []


def test_garbled_fields_are_named() -> None:
    jobs = [
        make(1, company_raw="", title="R&amp;D Engineer"),
        make(2, company_raw="", title="<b>Backend</b> Engineer"),
        make(3, company_raw="", title="", url=""),
    ]
    assert field_problems(jobs) == [
        "no company on any job",
        "empty titles",
        "undecoded entities in titles",
        "HTML fragments in titles",
        "jobs without a url",
    ]


def test_too_few_jobs_are_too_little_to_judge() -> None:
    assert field_problems([make(1, company_raw="")]) == []


def test_the_per_run_report_carries_the_field_problems() -> None:
    jobs = [make(i, company_raw="") for i in range(3)]
    report = observed_source_health(
        jobs=jobs,
        checked=[],
        queried=["lever"],
        failed=[],
        unavailable=[],
        now=datetime(2026, 11, 29, tzinfo=UTC),
        previous={},
    )
    assert report["lever"]["field_problems"] == ["no company on any job"]
    assert report["lever"]["last_fetch_status"] == "ok"


def test_a_failed_source_keeps_the_reason_it_gave() -> None:
    """A `failed` status with no reason leaves the next reader guessing.

    A transient refusal and a broken parser look the same in the status alone,
    and only the classified error tells them apart on the next run.
    """
    report = observed_source_health(
        jobs=[],
        checked=[],
        queried=["lever"],
        failed=["bayt"],
        unavailable=[],
        now=datetime(2026, 11, 29, tzinfo=UTC),
        previous={},
        reasons={"bayt": "source_blocked: 403 from the board"},
    )

    assert report["bayt"]["last_fetch_status"] == "failed"
    assert report["bayt"]["last_error"] == "source_blocked: 403 from the board"
    assert report["lever"]["last_error"] is None


def test_a_source_that_answered_keeps_no_stale_error() -> None:
    report = observed_source_health(
        jobs=[],
        checked=[],
        queried=["bayt"],
        failed=[],
        unavailable=[],
        now=datetime(2026, 11, 29, tzinfo=UTC),
        previous={"bayt": {"last_error": "source_blocked: 403", "last_successful_fetch": None}},
        reasons={"bayt": "source_blocked: 403"},
    )

    assert report["bayt"]["last_fetch_status"] == "ok"
    assert report["bayt"]["last_error"] is None


def test_a_failure_with_no_reason_recorded_stays_null() -> None:
    report = observed_source_health(
        jobs=[],
        checked=[],
        queried=[],
        failed=["bayt"],
        unavailable=[],
        now=datetime(2026, 11, 29, tzinfo=UTC),
        previous={},
    )

    assert report["bayt"]["last_error"] is None
