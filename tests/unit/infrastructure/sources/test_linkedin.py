"""The credentials-driven LinkedIn source, against a fake browser.

No network and no Chromium: the browser is a scripted fake that
answers voyager calls from a queue, and the clock, sleeper and jitter
are injected so pacing, cooldowns and the run interval are observable
without waiting real time. What is asserted is the source's own
discipline: stop on 403/429 and never retry, lock on a dead session,
validate the response shape before trusting it, degrade to the card
when a detail fetch keeps failing, and fail closed on a state file it
cannot read.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.config.settings import LinkedInSourceConfig
from app.domain.common.errors import (
    BlockedError,
    NeedsUserActionError,
    PermanentError,
)
from app.domain.ports import JobQuery
from app.infrastructure.sources.linkedin import LinkedInSource, LinkedInSourceState

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 11, 26, 12, 0, 0, tzinfo=UTC)


def _card_entity(job_id: str, *, title: str = "Backend Engineer") -> dict[str, Any]:
    return {
        "$type": "com.linkedin.voyager.dash.deco.search.JobPosting",
        "title": {"text": title},
        "primarySubtitle": {"text": "Acme"},
        "secondarySubtitle": {"text": "Cairo, Egypt"},
        "entityUrn": f"urn:li:jobPosting:{job_id}",
        "navigationUrl": f"https://www.linkedin.com/jobs/view/{job_id}/",
        "listedAt": 1764000000000,
    }


def _detail_body(*, title: str = "Backend Engineer") -> dict[str, Any]:
    return {
        "title": {"text": title},
        "description": {"text": "Build the platform.\nRequires Python."},
        "companyName": {"text": "Acme"},
        "listedAt": 1764000000000,
    }


class _FakeBrowser:
    """A scripted `LinkedInBrowserLike`.

    `search_pages` answers the clusters endpoint in order;
    `details` answers a posting's detail endpoint. Every call is
    recorded so a test can prove the source stopped calling.
    """

    def __init__(
        self,
        *,
        li_at: bool = True,
        csrf: str | None = "csrf-token",
        feed_url: str = "https://www.linkedin.com/feed/",
        sign_in_outcome: str = "signed_in",
        search_pages: list[tuple[int, Any]] | None = None,
        details: dict[str, list[tuple[int, Any]]] | None = None,
    ) -> None:
        self.li_at = li_at
        self.csrf = csrf
        self.feed_url = feed_url
        self.sign_in_outcome = sign_in_outcome
        self.sign_in_attempts: list[tuple[str, str]] = []
        self.search_pages = list(search_pages or [])
        self.details = {k: list(v) for k, v in (details or {}).items()}
        self.calls: list[str] = []
        self.opened = False
        self.closed = False

    async def open(self) -> None:
        self.opened = True

    async def close(self) -> None:
        self.closed = True

    async def goto_feed(self) -> str:
        return self.feed_url

    async def li_at_present(self) -> bool:
        return self.li_at

    async def csrf_token(self) -> str | None:
        return self.csrf

    async def sign_in(self, email: str, password: str) -> str:
        self.sign_in_attempts.append((email, password))
        if self.sign_in_outcome == "signed_in":
            self.li_at = True
            self.csrf = self.csrf or "csrf-token"
        return self.sign_in_outcome

    async def fetch_json(self, url: str, *, csrf: str) -> tuple[int, Any]:
        self.calls.append(url)
        if "dash/clusters" in url:
            assert self.search_pages, f"unexpected search call: {url}"
            return self.search_pages.pop(0)
        for job_id, queue in self.details.items():
            if f"jobPostings/{job_id}" in url:
                assert queue, f"unexpected detail call: {url}"
                return queue.pop(0)
        raise AssertionError(f"unexpected fetch: {url}")


def _source(
    tmp_path: Path,
    browser: _FakeBrowser,
    *,
    opt_in: bool = True,
    email: str = "",
    password: str = "",
    min_interval_minutes: int = 30,
    clock_now: datetime = _NOW,
) -> LinkedInSource:
    config = LinkedInSourceConfig(
        profile_dir=tmp_path, min_interval_minutes=min_interval_minutes
    )

    async def _no_sleep(_seconds: float) -> None:
        return None

    return LinkedInSource(
        config=config,
        opt_in=opt_in,
        email=email,
        password=password,
        browser_factory=lambda _headless: browser,
        clock=lambda: clock_now,
        sleeper=_no_sleep,
        jitter=lambda: 0.0,
    )


def _establish_session(tmp_path: Path) -> None:
    state = LinkedInSourceState(session_established_at=_NOW.isoformat())
    state.save(LinkedInSourceState.path_for(tmp_path))


_QUERY = JobQuery(keywords=("python",))


# -- the gate ---------------------------------------------------------------


async def test_without_the_opt_in_the_source_refuses_to_search(tmp_path: Path) -> None:
    browser = _FakeBrowser()
    source = _source(tmp_path, browser, opt_in=False)
    assert not await source.is_configured()
    with pytest.raises(BlockedError):
        await source.search(_QUERY)
    assert browser.calls == []


async def test_unconfigured_until_a_session_is_established(tmp_path: Path) -> None:
    browser = _FakeBrowser()
    source = _source(tmp_path, browser)
    assert not await source.is_configured()
    with pytest.raises(NeedsUserActionError):
        await source.search(_QUERY)
    _establish_session(tmp_path)
    assert await source.is_configured()


async def test_applications_through_linkedin_stay_manual(tmp_path: Path) -> None:
    assert not await _source(tmp_path, _FakeBrowser()).supports_application()


# -- the happy path -----------------------------------------------------------


async def test_a_search_maps_cards_and_details_and_remembers_seen_ids(
    tmp_path: Path,
) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(
        search_pages=[(200, {"included": [_card_entity("123"), _card_entity("456")]})],
        details={
            "123": [(200, _detail_body())],
            "456": [(200, _detail_body(title="Platform Engineer"))],
        },
    )
    source = _source(tmp_path, browser)
    jobs = await source.search(_QUERY)
    assert [job.external_id for job in jobs] == ["123", "456"]
    assert jobs[0].title == "Backend Engineer"
    assert jobs[0].company_raw == "Acme"
    assert jobs[0].location_raw == "Cairo, Egypt"
    assert "Build the platform." in jobs[0].description_html
    assert jobs[0].raw["degraded"] is False
    assert jobs[0].url == "https://www.linkedin.com/jobs/view/123/"

    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert set(state.seen) == {"123", "456"}
    assert state.last_search_at == _NOW.isoformat()
    assert browser.closed


async def test_seen_postings_are_not_refetched(tmp_path: Path) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(
        search_pages=[
            (200, {"included": [_card_entity("123")]}),
            (200, {"included": [_card_entity("123")]}),
        ],
        details={"123": [(200, _detail_body())]},
    )
    later = _NOW + timedelta(hours=1)
    source = _source(tmp_path, browser)
    await source.search(_QUERY)
    detail_calls = [url for url in browser.calls if "jobPostings" in url]
    assert len(detail_calls) == 1

    source2 = _source(tmp_path, browser, clock_now=later)
    jobs = await source2.search(_QUERY)
    assert jobs == []
    assert [url for url in browser.calls if "jobPostings" in url] == detail_calls


async def test_the_run_interval_is_enforced(tmp_path: Path) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(
        search_pages=[(200, {"included": [_card_entity("123")]})],
        details={"123": [(200, _detail_body())]},
    )
    source = _source(tmp_path, browser)
    await source.search(_QUERY)
    # Five minutes later, well inside the 30-minute floor: no new calls.
    soon = _source(tmp_path, browser, clock_now=_NOW + timedelta(minutes=5))
    assert await soon.search(_QUERY) == []
    assert len([url for url in browser.calls if "dash/clusters" in url]) == 1


# -- stop, never retry --------------------------------------------------------


async def test_a_403_stops_all_calls_and_locks_with_a_cooldown(tmp_path: Path) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(search_pages=[(403, None)])
    source = _source(tmp_path, browser)
    with pytest.raises(BlockedError):
        await source.search(_QUERY)
    assert len(browser.calls) == 1  # no retry, no second page

    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert state.lock_reason == "http_403"
    assert state.cooldown_step == 1
    assert state.locked(_NOW + timedelta(minutes=10))
    assert state.health == "alert"

    # While locked the source refuses before opening a browser at all.
    with pytest.raises(BlockedError):
        await source.search(_QUERY)
    assert len(browser.calls) == 1


async def test_a_429_locks_and_cooldowns_escalate(tmp_path: Path) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(search_pages=[(429, None), (429, None)])
    source = _source(tmp_path, browser)
    with pytest.raises(BlockedError):
        await source.search(_QUERY)
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    first_until = datetime.fromisoformat(str(state.locked_until))
    assert first_until - _NOW == timedelta(minutes=15)

    # After the cooldown a second 429 escalates to the one-hour step.
    later = _source(tmp_path, browser, clock_now=_NOW + timedelta(minutes=16))
    with pytest.raises(BlockedError):
        await later.search(_QUERY)
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    second_until = datetime.fromisoformat(str(state.locked_until))
    assert second_until - (_NOW + timedelta(minutes=16)) == timedelta(hours=1)


async def test_a_dead_session_locks_until_a_person_signs_in(tmp_path: Path) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(li_at=False)
    source = _source(tmp_path, browser)
    with pytest.raises(NeedsUserActionError):
        await source.search(_QUERY)
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert state.lock_reason == "session_expired"
    assert state.locked(_NOW + timedelta(days=30))
    assert not await source.is_configured()
    assert browser.calls == []


async def test_an_authwall_landing_is_treated_as_a_dead_session(tmp_path: Path) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(feed_url="https://www.linkedin.com/authwall?sessionRedirect")
    source = _source(tmp_path, browser)
    with pytest.raises(NeedsUserActionError):
        await source.search(_QUERY)
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert state.lock_reason == "session_expired"


async def test_a_401_mid_run_locks_the_session(tmp_path: Path) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(search_pages=[(401, None)])
    source = _source(tmp_path, browser)
    with pytest.raises(NeedsUserActionError):
        await source.search(_QUERY)
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert state.lock_reason == "session_expired"


# -- shape validation and degradation ----------------------------------------


async def test_a_search_shape_the_templates_do_not_know_fails_loudly(
    tmp_path: Path,
) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(search_pages=[(200, {"unexpected": "shape"})])
    source = _source(tmp_path, browser)
    # A 200 whose body matches no known container is the API having moved:
    # the run stops with a named refusal, never a silent misparse.
    with pytest.raises(PermanentError):
        await source.search(_QUERY)
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert state.shape_failures == 1
    assert state.health == "alert"


async def test_a_card_missing_a_required_field_is_skipped_not_invented(
    tmp_path: Path,
) -> None:
    _establish_session(tmp_path)
    broken = _card_entity("123")
    del broken["title"]
    browser = _FakeBrowser(
        search_pages=[(200, {"included": [broken, _card_entity("456")]})],
        details={"456": [(200, _detail_body())]},
    )
    source = _source(tmp_path, browser)
    jobs = await source.search(_QUERY)
    assert [job.external_id for job in jobs] == ["456"]
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert state.shape_failures == 1
    assert state.health == "alert"


async def test_a_failed_detail_fetch_degrades_to_the_card(tmp_path: Path) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(
        search_pages=[(200, {"included": [_card_entity("123")]})],
        details={"123": [(500, None)]},
    )
    source = _source(tmp_path, browser)
    jobs = await source.search(_QUERY)
    assert len(jobs) == 1
    assert jobs[0].raw["degraded"] is True
    assert jobs[0].description_html == ""
    assert jobs[0].title == "Backend Engineer"
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert state.detail_failures == 1


async def test_three_consecutive_shape_failures_degrade_the_rest_of_the_run(
    tmp_path: Path,
) -> None:
    _establish_session(tmp_path)
    ids = ["1", "2", "3", "4"]
    browser = _FakeBrowser(
        search_pages=[(200, {"included": [_card_entity(i) for i in ids]})],
        details={i: [(200, {"unexpected": "shape"})] for i in ids},
    )
    source = _source(tmp_path, browser)
    jobs = await source.search(_QUERY)
    assert [job.external_id for job in jobs] == ids
    assert all(job.raw["degraded"] for job in jobs)
    # The fourth posting was never fetched: the run stopped trusting details.
    assert [url for url in browser.calls if "jobPostings" in url] == [
        f"https://www.linkedin.com/voyager/api/jobs/jobPostings/{i}"
        for i in ("1", "2", "3")
    ]


# -- the state file fails closed ---------------------------------------------


async def test_an_unreadable_state_file_refuses_to_run(tmp_path: Path) -> None:
    path = LinkedInSourceState.path_for(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")
    source = _source(tmp_path, _FakeBrowser())
    assert not await source.is_configured()
    with pytest.raises(NeedsUserActionError):
        await source.search(_QUERY)


async def test_get_job_fetches_one_posting(tmp_path: Path) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(details={"123": [(200, _detail_body())]})
    source = _source(tmp_path, browser)
    job = await source.get_job("https://www.linkedin.com/jobs/view/123/")
    assert job.external_id == "123"
    assert "Requires Python." in job.description_html


async def test_get_job_refuses_a_shape_change_instead_of_guessing(
    tmp_path: Path,
) -> None:
    _establish_session(tmp_path)
    browser = _FakeBrowser(details={"123": [(200, {"unexpected": "shape"})]})
    source = _source(tmp_path, browser)
    with pytest.raises(PermanentError):
        await source.get_job("https://www.linkedin.com/jobs/view/123/")
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert state.shape_failures == 1


async def test_get_job_rejects_a_non_posting_url(tmp_path: Path) -> None:
    _establish_session(tmp_path)
    source = _source(tmp_path, _FakeBrowser())
    with pytest.raises(PermanentError):
        await source.get_job("https://www.linkedin.com/feed/")


# -- the session handoff clears the lock -------------------------------------


# -- credentials-driven sign-in ----------------------------------------------


async def test_credentials_make_the_source_configured_without_a_session(
    tmp_path: Path,
) -> None:
    source = _source(
        tmp_path, _FakeBrowser(), email="me@example.com", password="secret"
    )
    assert await source.is_configured()


async def test_an_expired_session_is_re_established_from_credentials(
    tmp_path: Path,
) -> None:
    """No manual handoff when credentials work: one sign-in, then the run."""
    _establish_session(tmp_path)
    browser = _FakeBrowser(
        li_at=False,
        csrf=None,
        sign_in_outcome="signed_in",
        search_pages=[(200, {"included": [_card_entity("123")]})],
        details={"123": [(200, _detail_body())]},
    )
    source = _source(tmp_path, browser, email="me@example.com", password="secret")

    jobs = await source.search(_QUERY)

    assert browser.sign_in_attempts == [("me@example.com", "secret")]
    assert len(jobs) == 1
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert state.lock_reason is None


async def test_rejected_credentials_lock_until_they_change(tmp_path: Path) -> None:
    browser = _FakeBrowser(li_at=False, csrf=None, sign_in_outcome="rejected")
    source = _source(tmp_path, browser, email="me@example.com", password="wrong")

    with pytest.raises(NeedsUserActionError):
        await source.search(_QUERY)

    assert browser.sign_in_attempts == [("me@example.com", "wrong")]
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert state.lock_reason == "credentials_rejected"

    # The same credentials are never retried.
    browser_same = _FakeBrowser(li_at=False, csrf=None, sign_in_outcome="rejected")
    source_same = _source(
        tmp_path, browser_same, email="me@example.com", password="wrong"
    )
    assert not await source_same.is_configured()
    with pytest.raises(BlockedError):
        await source_same.search(_QUERY)
    assert browser_same.sign_in_attempts == []

    # Changed credentials clear the lock and sign in directly.
    browser_new = _FakeBrowser(
        li_at=False,
        csrf=None,
        sign_in_outcome="signed_in",
        search_pages=[(200, {"included": []})],
    )
    source_new = _source(
        tmp_path, browser_new, email="me@example.com", password="new-secret"
    )
    assert await source_new.is_configured()
    await source_new.search(_QUERY)
    assert browser_new.sign_in_attempts == [("me@example.com", "new-secret")]


async def test_a_checkpoint_locks_for_a_person_not_a_retry(tmp_path: Path) -> None:
    browser = _FakeBrowser(li_at=False, csrf=None, sign_in_outcome="checkpoint")
    source = _source(tmp_path, browser, email="me@example.com", password="secret")

    with pytest.raises(NeedsUserActionError):
        await source.search(_QUERY)

    assert browser.sign_in_attempts == [("me@example.com", "secret")]
    state = LinkedInSourceState.load(LinkedInSourceState.path_for(tmp_path))
    assert state.lock_reason == "session_expired"


def test_the_state_round_trips_and_prunes_seen_ids(tmp_path: Path) -> None:
    path = LinkedInSourceState.path_for(tmp_path)
    stale = (_NOW - timedelta(hours=72)).isoformat()
    fresh = _NOW.isoformat()
    state = LinkedInSourceState(seen={"old": stale, "new": fresh})
    state.save(path)
    loaded = LinkedInSourceState.load(path)
    assert loaded.seen == {"old": stale, "new": fresh}
    loaded.prune_seen(_NOW)
    assert loaded.seen == {"new": fresh}


def test_a_successful_handoff_clears_the_lock(tmp_path: Path) -> None:
    path = LinkedInSourceState.path_for(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    state = LinkedInSourceState(
        locked_until=(_NOW + timedelta(hours=1)).isoformat(),
        lock_reason="http_403",
        cooldown_step=2,
        health="alert",
    )
    state.save(path)
    # What the session endpoint does after a manual sign-in:
    loaded = LinkedInSourceState.load(path)
    loaded.session_established_at = _NOW.isoformat()
    loaded.lock_reason = None
    loaded.locked_until = None
    loaded.cooldown_step = 0
    loaded.health = "ok"
    loaded.save(path)
    reloaded = LinkedInSourceState.load(path)
    assert not reloaded.locked(_NOW)
    assert reloaded.cooldown_step == 0
    assert reloaded.health == "ok"


def test_templates_load_and_describe_both_endpoints() -> None:
    import app.infrastructure.sources.linkedin as linkedin_module

    templates = linkedin_module.LinkedInTemplates.load(
        Path(linkedin_module.__file__).with_name("linkedin_templates.json")
    )
    assert templates.search["path"].startswith("/voyager/api/")
    assert templates.detail["path_template"].endswith("{job_id}")
    assert templates.raw["authwall_markers"]
