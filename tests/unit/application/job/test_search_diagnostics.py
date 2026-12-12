"""Empty results must not disguise lost source coverage."""

import pytest

from app.application.job.diagnostics import search_diagnostics


@pytest.mark.parametrize(
    ("jobs", "excluded", "health", "queried", "filtered", "expected"),
    [
        ([], [], {}, 0, 0, "source_unavailable"),
        ([], [], {}, 1, 0, "no_matches"),
        ([], [], {}, 1, 4, "all_excluded"),
        ([], [{"excluded_reasons": ["geographic_hiring_excluded"]}], {}, 1, 0, "all_excluded"),
        (
            [],
            [],
            {"feed": {"last_fetch_status": "failed", "last_error": "deadline exceeded"}},
            1,
            0,
            "source_failure",
        ),
        ([{"id": "job"}], [], {"feed": {"last_fetch_status": "failed"}}, 1, 0, "partial_results"),
        ([{"id": "job"}], [], {}, 1, 0, "matches_found"),
    ],
)
def test_search_outcomes(jobs, excluded, health, queried, filtered, expected):
    result = search_diagnostics(
        jobs=jobs,
        excluded=excluded,
        source_health=health,
        sources_queried=queried,
        filtered=filtered,
    )
    assert result["outcome"] == expected
    assert result["is_personal_fit_score"] is False


async def test_target_loop_timeout_and_source_health_survive():
    import asyncio

    from app.application.job.discovery_loop import discover_until_target

    async def source(args):
        await asyncio.sleep(1)
        return {}

    async def qualifies(item):
        return True

    result = await discover_until_target(
        source,
        qualifies,
        base_args={"query": "engineer"},
        source_names=["slow"],
        target=2,
        time_cap_seconds=0.01,
    )
    assert result.stopped_because == "time_cap"
    assert result.errors[0]["status"] == "timed_out"


def test_a_failed_preflight_is_not_reported_as_unconfigured():
    result = search_diagnostics(
        jobs=[],
        excluded=[],
        source_health={
            "feed": {"last_fetch_status": "failed", "last_error": "source deadline exceeded"}
        },
        sources_queried=0,
    )
    assert result["outcome"] == "source_failure"
