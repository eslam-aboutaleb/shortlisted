from __future__ import annotations

from app.application.job.board_scan import (
    BoardFit,
    BoardScore,
    best_boards,
    fit_from_args,
    score_board,
    slugs_from_urls,
    suits_remote_candidate,
)
from app.domain.ports import RawJob


def raw(title: str, location: str | None = None, remote: bool | None = None) -> RawJob:
    return RawJob(
        source="ashby",
        external_id=title,
        url="https://x/" + title,
        title=title,
        description_html="",
        company_raw="Acme",
        location_raw=location,
        remote=remote,
    )


def test_slugs_come_from_board_urls_and_page_words_are_skipped() -> None:
    urls = [
        "https://jobs.ashbyhq.com/Supabase/abc-123",
        "https://jobs.ashbyhq.com/supabase",
        "https://jobs.ashbyhq.com/robots.txt",
        "https://jobs.ashbyhq.com/abode%20money",
        "https://jobs.ashbyhq.com/1password/form",
        "https://elsewhere.example/notaboard",
    ]

    assert slugs_from_urls("ashby", urls) == ["supabase", "1password"]


def test_greenhouse_boards_on_both_hosts_count() -> None:
    urls = ["https://boards.greenhouse.io/acme/jobs/1", "https://job-boards.greenhouse.io/beta"]

    assert slugs_from_urls("greenhouse", urls) == ["acme", "beta"]


FIT = BoardFit(roles=("python", "machine learning", "ai engineer"), country="EG", remote_only=True)


def test_without_choices_every_role_suits() -> None:
    assert suits_remote_candidate(raw("Account Executive", "Munich", False))
    assert score_board("ashby", "x", [raw("Cook", "Rome", False)]).suitable == 1


def test_fit_comes_from_the_command_line_flags() -> None:
    fit, rest = fit_from_args(["--roles", "python, nlp", "--country", "eg", "--remote-only", "u"])

    assert fit == BoardFit(("python", "nlp"), "EG", True) and rest == ["u"]
    assert fit_from_args([]) == (BoardFit(), [])


def test_a_role_of_the_wanted_kind_in_an_open_place_suits_the_candidate() -> None:
    assert suits_remote_candidate(raw("Senior Python Engineer", "Remote", True), FIT)
    assert suits_remote_candidate(raw("Machine Learning Engineer", "Remote · EMEA", True), FIT)
    assert suits_remote_candidate(raw("AI Engineer", None, None), FIT)


def test_wrong_kind_onsite_or_country_locked_roles_do_not_suit() -> None:
    assert not suits_remote_candidate(raw("Account Executive", "Remote", True), FIT)
    assert not suits_remote_candidate(raw("Python Engineer", "Munich", False), FIT)
    assert not suits_remote_candidate(raw("Python Engineer", "Canada Only", True), FIT)
    # A market/HQ label is not an explicit restriction on remote residence.
    assert suits_remote_candidate(raw("Python Engineer", "San Francisco · Remote", True), FIT)


def test_boards_rank_by_suitable_roles_and_empty_ones_are_dropped() -> None:
    scores = [
        score_board("ashby", "few", [raw("Python Engineer", "Remote", True)], FIT),
        score_board("ashby", "none", [raw("Account Executive", "Remote", True)], FIT),
        score_board(
            "lever",
            "many",
            [raw("Python Engineer", "Remote", True), raw("AI Engineer", "Remote", True)],
            FIT,
        ),
    ]

    best = best_boards(scores, keep=5)

    assert [(s.ats, s.slug, s.suitable) for s in best] == [
        ("lever", "many", 2),
        ("ashby", "few", 1),
    ]
    assert best_boards(scores, keep=1) == [BoardScore("lever", "many", 2, 2)]
