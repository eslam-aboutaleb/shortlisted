from __future__ import annotations

from typing import Any

from app.application.job.discovery_loop import (
    QUERY_VARIANTS,
    discover_until_target,
    plan_rounds,
)


def job(job_id: str) -> dict[str, Any]:
    return {"id": job_id, "ranking": {"title_matches": 1}}


class Search:
    """Replays scripted pass results and records the arguments of every pass."""

    def __init__(self, passes: list[list[str]], fail_on: int | None = None) -> None:
        self.passes, self.fail_on, self.calls = passes, fail_on, []

    async def __call__(self, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(args)
        index = len(self.calls) - 1
        if self.fail_on == index:
            raise ConnectionError("source down")
        ids = self.passes[index] if index < len(self.passes) else []
        return {"jobs": [job(i) for i in ids], "sources_queried": 2, "errors": []}


async def accept_all(_: dict[str, Any]) -> bool:
    return True


async def test_it_keeps_searching_past_empty_passes_until_the_target() -> None:
    search = Search([[], [], ["a", "b"], ["c", "d", "e"]])

    result = await discover_until_target(
        search, accept_all, base_args={"query": "python"}, source_names=["ashby"], target=5
    )

    assert result.target_met and result.stopped_because == "target_met"
    assert [j["id"] for j in result.jobs] == ["a", "b", "c", "d", "e"]
    assert len(result.rounds) == 4
    assert [r["qualifying_total"] for r in result.rounds] == [0, 0, 2, 5]


async def test_each_round_rotates_the_wording() -> None:
    search = Search([])

    await discover_until_target(
        search,
        accept_all,
        base_args={"query": "python"},
        source_names=["ashby"],
        target=5,
        max_rounds=3,
    )

    assert [c["query"] for c in search.calls] == ["python", QUERY_VARIANTS[0], QUERY_VARIANTS[1]]
    assert search.calls[1]["roles"] == [QUERY_VARIANTS[0]]


async def test_sources_are_rotated_in_groups_of_five() -> None:
    names = [f"s{i}" for i in range(7)]

    rounds = plan_rounds("python", names, max_rounds=2)

    assert rounds[0].source_names == tuple(names[:5])
    assert rounds[1].source_names == tuple(names[5:])


async def test_it_stops_when_the_rounds_are_spent_and_says_so() -> None:
    result = await discover_until_target(
        Search([["a"]]),
        accept_all,
        base_args={"query": "python"},
        source_names=["x"],
        target=5,
        max_rounds=2,
    )

    assert not result.target_met
    assert result.stopped_because == "rounds_spent"
    assert [j["id"] for j in result.jobs] == ["a"]


async def test_it_stops_at_the_time_cap() -> None:
    ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0])

    result = await discover_until_target(
        Search([[], []]),
        accept_all,
        base_args={"query": "python"},
        source_names=["x"],
        target=5,
        time_cap_seconds=50,
        clock=lambda: next(ticks),
    )

    assert result.stopped_because == "time_cap"
    assert len(result.rounds) == 1


async def test_a_job_the_caller_rejects_does_not_count_and_is_not_asked_twice() -> None:
    asked: list[str] = []

    async def reject_b(item: dict[str, Any]) -> bool:
        asked.append(item["id"])
        return item["id"] != "b"

    result = await discover_until_target(
        Search([["a", "b"], ["b", "c"]]),
        reject_b,
        base_args={"query": "python"},
        source_names=["x"],
        target=2,
        max_rounds=2,
    )

    assert [j["id"] for j in result.jobs] == ["a", "c"]
    assert asked == ["a", "b", "c"]


async def test_a_failed_round_does_not_end_the_discovery() -> None:
    result = await discover_until_target(
        Search([[], ["a"]], fail_on=0),
        accept_all,
        base_args={"query": "python"},
        source_names=["x"],
        target=1,
    )

    assert result.target_met
    assert result.rounds[0]["error"] == "ConnectionError"


async def test_progress_is_reported_after_every_round() -> None:
    seen: list[dict[str, Any]] = []

    async def progress(entry: dict[str, Any]) -> None:
        seen.append(entry)

    await discover_until_target(
        Search([[], ["a"]]),
        accept_all,
        base_args={"query": "python"},
        source_names=["x"],
        target=1,
        progress=progress,
    )

    assert [e["round"] for e in seen] == [1, 2]
    assert seen[-1]["qualifying_total"] == 1 and seen[-1]["target"] == 1


async def test_without_named_sources_the_search_is_left_unrestricted() -> None:
    search = Search([])

    await discover_until_target(
        search,
        accept_all,
        base_args={"query": "q", "source_names": ["old"]},
        source_names=[],
        target=1,
        max_rounds=1,
    )

    assert "source_names" not in search.calls[0]


async def test_the_target_is_held_to_the_allowed_range() -> None:
    result = await discover_until_target(
        Search([]), accept_all, base_args={"query": "q"}, source_names=[], target=99, max_rounds=1
    )

    assert result.target == 10


def test_remote_roles_that_name_no_closed_country_are_open() -> None:
    from app.application.job.discovery_loop import open_to_remote_candidate as ok

    assert ok({"remote_type": "REMOTE", "location": []})
    assert ok({"remote_type": "REMOTE", "location": ["Remote", "Global"]})
    assert ok({"remote_type": "UNKNOWN", "location": ["Remote", "EMEA"]})
    assert ok({"remote_type": "REMOTE", "location": ["Egypt", "Remote"]})


def test_onsite_and_country_locked_roles_are_not_open() -> None:
    from app.application.job.discovery_loop import open_to_remote_candidate as ok

    def closed(item: dict) -> bool:
        return not ok(item, country="EG", remote_only=True)

    assert closed({"remote_type": "ONSITE", "location": []})
    assert closed({"remote_type": "ONSITE", "location": ["Munich"]})
    assert closed({"remote_type": "REMOTE", "location": ["Canada Only"]})
    # A source location label alone does not establish a work-residence restriction.
    assert not closed({"remote_type": "REMOTE", "location": ["United States · Remote"]})


def test_with_no_choice_made_nothing_is_closed() -> None:
    from app.application.job.discovery_loop import open_to_remote_candidate as ok

    assert ok({"remote_type": "ONSITE", "location": ["Munich"]})
    assert ok({"remote_type": "REMOTE", "location": ["Canada Only"]})
    assert ok({"remote_type": "REMOTE", "location": ["Remote"], "description": "US only."})
    # a country chosen without remote-only keeps on-site roles in that country
    assert ok({"remote_type": "ONSITE", "location": ["Cairo"]}, country="EG")
    assert not ok({"remote_type": "ONSITE", "location": ["Munich"]}, remote_only=True)


def test_another_chosen_country_is_matched_by_the_shared_assessment() -> None:
    from app.application.job.discovery_loop import open_to_remote_candidate as ok

    text = "Candidates must be based in Canada. Canada only."
    assert not ok(
        {"remote_type": "REMOTE", "location": ["Remote"], "description": text}, country="DE"
    )
    assert ok(
        {"remote_type": "REMOTE", "location": ["Remote"], "description": "Worldwide."}, country="DE"
    )


def test_description_wording_closes_a_role_to_egypt() -> None:
    from app.application.job.discovery_loop import open_to_remote_candidate as ok

    def role(text: str) -> bool:
        return ok(
            {"remote_type": "REMOTE", "location": ["Remote"], "description": text}, country="EG"
        )

    assert not role("This role is US only. You must be located in the United States.")
    assert not role("Candidates must be based in Canada.")
    assert role("We need overlap with EST hours every day.")
    # Personal authorization is unknown, not an inferred residence exclusion.
    assert role("You must be authorized to work in the US.")
    assert not role("Open worldwide, excluding Egypt and the MENA region.")
    assert not role("Remote across Europe. UK-based candidates only.")


def test_description_that_hires_worldwide_stays_open() -> None:
    from app.application.job.discovery_loop import open_to_remote_candidate as ok

    def role(text: str) -> bool:
        return ok(
            {"remote_type": "REMOTE", "location": ["Remote"], "description": text}, country="EG"
        )

    assert role("")
    assert role("Build ML systems with a friendly team.")
    assert role("We hire worldwide. Overlap with EST hours is a plus, US only for payroll.")
    assert role("Anywhere in EMEA or Africa. Must be located in Cairo or nearby.")
