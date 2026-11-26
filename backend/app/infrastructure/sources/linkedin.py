"""The credentials-driven LinkedIn source (spec §11).

LinkedIn's User Agreement prohibits third-party scraping and browser
automation, so this source exists only the moment the operator
supplies their own LinkedIn credentials in settings — that supply is
the explicit, informed decision, recorded with full knowledge of what
it carries:

* it violates LinkedIn's User Agreement, whatever care is taken;
* the private API it reads can change shape without notice, and the
  response to that is to stop and say so, never to guess;
* the signed-in account behind it can be restricted or banned, which
  is why the operator is told to use a separate account.

Given that decision, the source's whole design is de-escalation, in
the spirit of the patterns that keep long-running scrapers alive:

* **Slow by default.** One signed-in session, one search window per
  run, a configurable floor of 30 minutes between runs, a bounded
  page count, a bounded number of detail fetches, and a jittered
  pause between every call. A job that surfaces an hour late is
  still a job; a banned account finds nothing.
* **Stop, never retry.** A 403 or 429 ends the run immediately,
  starts an escalating cooldown recorded on disk, and surfaces as a
  `BlockedError` the discovery loop never blind-retries. A 401 or an
  authwall redirect means the session died: the source locks until a
  person signs in again through the session endpoint.
* **The operator's own credentials, and nothing else.** Credentials
  come from the deployment's own settings, are used for one automated
  sign-in attempt per expired session, and are never written to the
  state file or logs. A checkpoint or 2FA challenge falls back to a
  manual sign-in in a headed browser on the source's own persistent
  profile; credentials LinkedIn rejects are never retried until they
  change.
* **Shape validation over parsing optimism.** Every response is
  checked against the externalised templates in
  `linkedin_templates.json`. A response that does not match stops
  detail fetching, degrades to card-level data, raises the scrape
  health to ``alert``, and is logged — the failure mode is loud and
  cheap, never silent and wrong.
* **Degrade to card.** A posting whose detail fetch keeps failing is
  still a real posting: it is returned with the card's fields and an
  empty description rather than dropped or retried hot.

The hard egress deny on LinkedIn hosts stays in place for every ATS
application run; only this source's own runs carry the
``allow_linkedin`` flag the supplied credentials granted.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import random
import re
from asyncio import sleep
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.config.settings import BrowserSettings, LinkedInSourceConfig
from app.domain.common.errors import (
    BlockedError,
    NeedsUserActionError,
    PermanentError,
    TransientError,
)
from app.domain.ports import JobQuery, RawJob
from app.infrastructure.browser.manager import BrowserManager
from app.infrastructure.browser.routes import EgressPolicy
from app.infrastructure.sources.client import Sleeper

logger = logging.getLogger(__name__)

#: Where the run state lives, inside the source's profile directory.
_STATE_FILENAME = "linkedin-source-state.json"

#: How long a seen posting id suppresses a detail refetch. Longer than any
#: reasonable search window, short enough that state stays small.
_SEEN_TTL = timedelta(hours=48)

#: Escalating cooldowns after each consecutive 403/429. The cooldown never
#: becomes permanent on its own — a person reviewing the lock is the reset,
#: not a timer that learned to wait forever.
_COOLDOWNS = (timedelta(minutes=15), timedelta(hours=1), timedelta(hours=6))

#: Consecutive detail shape failures before the run stops parsing details and
#: degrades the rest to cards: one failure is a broken posting, three in a
#: row is a changed API.
_SHAPE_FAILURE_LIMIT = 3

#: Jittered pause between network calls. Deliberately slow for a signed-in
#: personal account; the interval floor between runs does the heavy lifting.
_PAUSE_RANGE = (0.5, 1.2)

_HEALTH_OK = "ok"
_HEALTH_ALERT = "alert"


class _ShapeChangedError(Exception):
    """Internal control flow: a response matched no template container."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


@dataclass(slots=True)
class LinkedInSourceState:
    """The source's durable memory, one JSON file in the profile directory.

    An unreadable or malformed state file fails CLOSED: the run refuses
    to start and asks a person to look, because guessing about which
    postings were already fetched or which cooldown is running is how a
    careful source becomes a hot one.
    """

    seen: dict[str, str] = field(default_factory=dict)
    last_search_at: str | None = None
    locked_until: str | None = None
    lock_reason: str | None = None
    cooldown_step: int = 0
    session_established_at: str | None = None
    credentials_hash: str | None = None
    health: str = _HEALTH_OK
    detail_failures: int = 0
    shape_failures: int = 0

    @classmethod
    def path_for(cls, profile_dir: Path) -> Path:
        return profile_dir / _STATE_FILENAME

    @classmethod
    def load(cls, path: Path) -> LinkedInSourceState:
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("seen", {}), dict):
                raise TypeError("state root or `seen` is not an object")
            return cls(
                seen={str(k): str(v) for k, v in raw.get("seen", {}).items()},
                last_search_at=raw.get("last_search_at"),
                locked_until=raw.get("locked_until"),
                lock_reason=raw.get("lock_reason"),
                cooldown_step=int(raw.get("cooldown_step", 0)),
                session_established_at=raw.get("session_established_at"),
                credentials_hash=raw.get("credentials_hash"),
                health=str(raw.get("health", _HEALTH_OK)),
                detail_failures=int(raw.get("detail_failures", 0)),
                shape_failures=int(raw.get("shape_failures", 0)),
            )
        except (OSError, ValueError, TypeError) as exc:
            raise NeedsUserActionError(
                "the LinkedIn source's state file is unreadable; refusing to "
                "run because guessing about cooldowns and fetched postings is "
                "how a slow source becomes a hot one",
                prompt=(
                    f"Inspect or remove the state file at {path} and let the "
                    "source start fresh. No LinkedIn data is lost: the file "
                    "only remembers seen postings, cooldowns and the session "
                    "handoff time."
                ),
            ) from exc

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "seen": self.seen,
            "last_search_at": self.last_search_at,
            "locked_until": self.locked_until,
            "lock_reason": self.lock_reason,
            "cooldown_step": self.cooldown_step,
            "session_established_at": self.session_established_at,
            "credentials_hash": self.credentials_hash,
            "health": self.health,
            "detail_failures": self.detail_failures,
            "shape_failures": self.shape_failures,
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)

    def locked(self, now: datetime) -> bool:
        if self.lock_reason in ("session_expired", "credentials_rejected"):
            return True
        until = _parse_ts(self.locked_until)
        return until is not None and until > now

    def prune_seen(self, now: datetime) -> None:
        cutoff = now - _SEEN_TTL
        self.seen = {
            job_id: ts for job_id, ts in self.seen.items() if (_parse_ts(ts) or now) >= cutoff
        }


@dataclass(frozen=True, slots=True)
class LinkedInTemplates:
    """The externalised request and shape expectations.

    The private API these describe changes without notice; that is a
    *when*, not an *if*. Keeping every URL, field list and id pattern
    in one JSON file means a shape change is a config edit and a loud
    failure, not a silent misparse in compiled code.
    """

    raw: dict[str, Any]

    @classmethod
    def load(cls, path: Path) -> LinkedInTemplates:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PermanentError(f"LinkedIn templates unreadable: {exc}") from exc
        for key in ("host", "feed_path", "authwall_markers", "search", "detail"):
            if key not in raw:
                raise PermanentError(f"LinkedIn templates missing {key!r}")
        return cls(raw=raw)

    @property
    def search(self) -> dict[str, Any]:
        value: dict[str, Any] = self.raw["search"]
        return value

    @property
    def detail(self) -> dict[str, Any]:
        value: dict[str, Any] = self.raw["detail"]
        return value


@runtime_checkable
class LinkedInBrowserLike(Protocol):
    """The slice of a browser the source uses, so tests can fake it."""

    async def open(self) -> None: ...

    async def close(self) -> None: ...

    async def goto_feed(self) -> str:
        """Open the signed-in feed; return the URL the page ended on."""
        ...

    async def li_at_present(self) -> bool: ...

    async def csrf_token(self) -> str | None: ...

    async def sign_in(self, email: str, password: str) -> str:
        """One login attempt; "signed_in", "checkpoint" or "rejected"."""
        ...

    async def fetch_json(self, url: str, *, csrf: str) -> tuple[int, Any]: ...


class LinkedInBrowser:
    """The production browser: one persistent plain-Chromium profile.

    The profile is the source's own directory, not anyone's daily
    browser, and the same egress guard that fences ATS runs is
    installed here too — raised to allow LinkedIn hosts for this one
    purpose, and nothing else.
    """

    def __init__(
        self,
        settings: BrowserSettings,
        *,
        profile_dir: Path,
        headless: bool,
    ) -> None:
        scoped = settings.model_copy(update={"profile_dir": profile_dir, "headless": headless})
        policy = EgressPolicy.for_run(
            target_host="www.linkedin.com",
            extra_hosts={"linkedin.com", "static.licdn.com", "media.licdn.com"},
            settings=settings,
            allow_linkedin=True,
        )
        self._manager = BrowserManager(scoped, policy=policy)

    async def open(self) -> None:
        await self._manager.launch(target_host="www.linkedin.com", persistent=True)

    async def close(self) -> None:
        await self._manager.close()

    async def goto_feed(self) -> str:
        await self._manager.navigate("https://www.linkedin.com/feed/")
        return str(self._manager.page.url)

    async def _cookies(self) -> list[dict[str, Any]]:
        cookies: list[dict[str, Any]] = await self._manager.context.cookies(
            "https://www.linkedin.com"
        )
        return cookies

    async def li_at_present(self) -> bool:
        return any(c.get("name") == "li_at" for c in await self._cookies())

    async def csrf_token(self) -> str | None:
        for cookie in await self._cookies():
            if cookie.get("name") == "JSESSIONID":
                return str(cookie.get("value", "")).strip('"') or None
        return None

    async def sign_in(self, email: str, password: str) -> str:
        """One automated login attempt; the outcome, classified.

        ``signed_in``: the session cookie landed. ``checkpoint``:
        LinkedIn wants something only a person can provide (2FA, a
        captcha, an unusual-activity challenge) — the run hands off to
        the manual session endpoint. ``rejected``: LinkedIn showed a
        wrong-credentials error — retrying those credentials can only
        get the account restricted, so the caller locks until they
        change. Anything unrecognised is treated as a checkpoint,
        because guessing wrong in that direction costs a paused run,
        not a banned account.
        """
        page = self._manager.page
        await self._manager.navigate("https://www.linkedin.com/login")
        try:
            username = page.locator("input#username, input[autocomplete*='username']").first
            await username.wait_for(state="visible", timeout=10_000)
            await username.fill(email)
            password_input = page.locator(
                "input#password, input[autocomplete='current-password']"
            ).first
            if not await password_input.count() or not await password_input.is_visible():
                # The two-step flow: email first, the password field after a
                # Continue / "Sign in with email" click.
                for label in ("Continue", "Sign in with email"):
                    button = page.get_by_role("button", name=label)
                    if await button.count():
                        await button.first.click()
                        break
                await password_input.wait_for(state="visible", timeout=10_000)
            await password_input.fill(password)
            await page.click("button[type=submit]")
        except PlaywrightError:
            # No usable form (a Cloudflare interstitial, a redesigned page):
            # a person has to look, which is what a checkpoint handoff means.
            return "checkpoint"
        # A timeout just means: classify whatever page we ended on.
        with contextlib.suppress(PlaywrightTimeoutError):
            await page.wait_for_url(
                re.compile(r"feed|checkpoint|challenge|security_verification"),
                timeout=15_000,
            )
        if await self.li_at_present():
            return "signed_in"
        if re.search(r"checkpoint|challenge|security_verification", str(page.url)):
            return "checkpoint"
        for credential_field in ("password", "username"):
            error = page.locator(f"#error-for-{credential_field}")
            try:
                if await error.count() and (await error.inner_text()).strip():
                    return "rejected"
            except PlaywrightError:
                return "checkpoint"
        return "checkpoint"

    async def fetch_json(self, url: str, *, csrf: str) -> tuple[int, Any]:
        """Fetch a voyager endpoint from the page's own origin.

        Running the call inside the page keeps the browser's ordinary
        session semantics — cookies, origin, referrer — instead of
        re-implementing them beside it.
        """
        result = await self._manager.page.evaluate(
            """
            async ([url, csrf]) => {
                const res = await fetch(url, {
                    credentials: "include",
                    headers: {
                        "csrf-token": csrf,
                        "x-restli-protocol-version": "2.0.0",
                    },
                });
                const text = await res.text();
                let body = null;
                try { body = JSON.parse(text); } catch (err) { body = null; }
                return {status: res.status, body};
            }
            """,
            [url, csrf],
        )
        return int(result.get("status", 0)), result.get("body")

    async def wait_for_sign_in(
        self,
        *,
        timeout_seconds: float = 600,
        poll_seconds: float = 2.0,
        sleeper: Sleeper = sleep,
        clock: Callable[[], float] | None = None,
    ) -> bool:
        """Wait for a person to finish signing in in the headed window."""
        import time

        monotonic = clock or time.monotonic
        deadline = monotonic() + timeout_seconds
        while monotonic() < deadline:
            if await self.li_at_present():
                return True
            await sleeper(poll_seconds)
        return False


class LinkedInSource:
    """The opt-in LinkedIn job source. Everything about it is above."""

    name = "linkedin"

    def __init__(
        self,
        *,
        config: LinkedInSourceConfig,
        opt_in: bool,
        email: str = "",
        password: str = "",
        browser_settings: BrowserSettings | None = None,
        browser_factory: Callable[[bool], LinkedInBrowserLike] | None = None,
        templates_path: Path | None = None,
        clock: Callable[[], datetime] = _utcnow,
        sleeper: Sleeper = sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._config = config
        self._opt_in = opt_in
        self._email = email
        self._password = password
        self._state_path = LinkedInSourceState.path_for(config.profile_dir)
        self._templates = LinkedInTemplates.load(
            templates_path or Path(__file__).with_name("linkedin_templates.json")
        )
        if browser_factory is None:
            if browser_settings is None:
                raise PermanentError(
                    "the LinkedIn source needs browser settings or a browser factory"
                )

            def browser_factory(headless: bool) -> LinkedInBrowserLike:
                return LinkedInBrowser(
                    browser_settings,
                    profile_dir=config.profile_dir,
                    headless=headless,
                )

        self._browser_factory = browser_factory
        self._clock = clock
        self._sleeper = sleeper
        self._jitter = jitter

    # -- port ---------------------------------------------------------------

    @property
    def requires_credentials(self) -> bool:
        """The operator's own credentials, or the session they establish."""
        return True

    @property
    def _credentials(self) -> tuple[str, str] | None:
        if self._email and self._password:
            return self._email, self._password
        return None

    def _credentials_hash(self) -> str | None:
        credentials = self._credentials
        if credentials is None:
            return None
        return hashlib.sha256(f"{credentials[0]}\n{credentials[1]}".encode()).hexdigest()

    def _reset_stale_credential_lock(self, state: LinkedInSourceState) -> None:
        """A credentials_rejected lock ends when the credentials change.

        The lock's whole point is to never retry credentials LinkedIn
        refused; a changed hash means a person updated them, which is
        exactly the reset the lock waits for.
        """
        if state.lock_reason != "credentials_rejected":
            return
        current = self._credentials_hash()
        if current is not None and current != state.credentials_hash:
            logger.info("linkedin credentials changed; clearing the rejection lock")
            state.lock_reason = None
            state.locked_until = None
            state.health = _HEALTH_OK
            state.save(self._state_path)

    async def is_configured(self) -> bool:
        if not self._opt_in:
            return False
        try:
            state = LinkedInSourceState.load(self._state_path)
        except NeedsUserActionError:
            logger.warning("linkedin source state unreadable; source unavailable")
            return False
        self._reset_stale_credential_lock(state)
        if state.locked(self._clock()):
            return False
        return state.session_established_at is not None or self._credentials is not None

    async def supports_application(self) -> bool:
        """Applying through LinkedIn stays manual whatever the opt-in says."""
        return False

    async def close(self) -> None:
        """Browsers are opened and closed per run; nothing lingers."""

    # -- the run ------------------------------------------------------------

    async def search(self, query: JobQuery) -> list[RawJob]:
        if not self._opt_in:
            raise BlockedError(
                "the LinkedIn source ran without the operator's automation opt-in",
                rule="linkedin_opt_in",
            )
        state = LinkedInSourceState.load(self._state_path)
        now = self._clock()
        self._reset_stale_credential_lock(state)
        if state.locked(now):
            raise BlockedError(
                f"the LinkedIn source is locked ({state.lock_reason or 'cooldown'})",
                rule="linkedin_locked",
            )
        if state.session_established_at is None and self._credentials is None:
            raise NeedsUserActionError(
                "the LinkedIn source has no signed-in session",
                prompt=(
                    "Sign in through the LinkedIn session endpoint. A headed "
                    "browser opens on its own profile and you sign in yourself."
                ),
            )
        last = _parse_ts(state.last_search_at)
        min_interval = timedelta(minutes=self._config.min_interval_minutes)
        if last is not None and now - last < min_interval:
            logger.info(
                "linkedin source skipping: %.0fs of the %ss interval elapsed",
                (now - last).total_seconds(),
                min_interval.total_seconds(),
            )
            return []

        browser = self._browser_factory(True)
        jobs: list[RawJob] = []
        try:
            await browser.open()
            csrf = await self._require_session(browser, state)
            cards = await self._search_window(browser, csrf, query, state)
            new_cards = [c for c in cards if c.job_id not in state.seen]
            jobs = await self._fetch_details(browser, csrf, new_cards, state)
        finally:
            await browser.close()

        finished = self._clock()
        state.prune_seen(finished)
        state.last_search_at = finished.isoformat()
        state.save(self._state_path)
        return jobs

    async def get_job(self, job_url: str) -> RawJob:
        if not self._opt_in:
            raise BlockedError(
                "the LinkedIn source ran without the operator's automation opt-in",
                rule="linkedin_opt_in",
            )
        state = LinkedInSourceState.load(self._state_path)
        self._reset_stale_credential_lock(state)
        if state.locked(self._clock()):
            raise BlockedError(
                f"the LinkedIn source is locked ({state.lock_reason or 'cooldown'})",
                rule="linkedin_locked",
            )
        job_id = self._job_id_from_url(job_url)
        if job_id is None:
            raise PermanentError(f"not a LinkedIn job posting URL: {job_url}")
        browser = self._browser_factory(True)
        try:
            await browser.open()
            csrf = await self._require_session(browser, state)
            status, body = await self._fetch_detail_once(browser, csrf, job_id, state)
            if status != 200 or not isinstance(body, dict):
                raise TransientError(f"LinkedIn detail fetch answered {status}")
            raw = self._map_detail(job_id, body, card=None)
            if raw is None:
                self._record_shape_failure(state)
                state.save(self._state_path)
                raise PermanentError(
                    "the LinkedIn detail response no longer matches the "
                    "templates; refusing to guess"
                )
            state.save(self._state_path)
            return raw
        finally:
            await browser.close()

    # -- session and lock discipline ----------------------------------------

    async def _require_session(
        self, browser: LinkedInBrowserLike, state: LinkedInSourceState
    ) -> str:
        """The signed-in session, re-established from credentials when possible.

        An expired session gets exactly one automated sign-in attempt
        with the configured credentials. A rejected attempt locks until
        the credentials change; a checkpoint locks for a person; only a
        live session continues.
        """
        expired = not await browser.li_at_present()
        csrf: str | None = None
        final_url = ""
        if not expired:
            final_url = await browser.goto_feed()
            markers = self._templates.raw["authwall_markers"]
            expired = any(marker in final_url for marker in markers)
        if not expired:
            csrf = await browser.csrf_token()
            expired = csrf is None
        if expired and self._credentials is not None:
            outcome = await browser.sign_in(*self._credentials)
            if outcome == "rejected":
                state.credentials_hash = self._credentials_hash()
                self._lock(state, reason="credentials_rejected", until=None)
                raise NeedsUserActionError(
                    "LinkedIn rejected the configured credentials",
                    prompt=(
                        "Update APP_SOURCES__LINKEDIN__EMAIL and "
                        "APP_SOURCES__LINKEDIN__PASSWORD. The source locked "
                        "rather than retry credentials LinkedIn refused, "
                        "because retrying them can get the account restricted."
                    ),
                )
            if outcome == "checkpoint":
                self._lock(state, reason="session_expired", until=None)
                raise NeedsUserActionError(
                    "LinkedIn asked for a verification only a person can solve",
                    prompt=(
                        "Solve it through the LinkedIn session endpoint: a "
                        "headed browser opens on the source's profile. The "
                        "source stays locked until a person signs in."
                    ),
                )
            state.session_established_at = self._clock().isoformat()
            state.health = _HEALTH_OK
            state.save(self._state_path)
            csrf = await browser.csrf_token()
            expired = csrf is None
        if expired or csrf is None:
            self._lock(state, reason="session_expired", until=None)
            raise NeedsUserActionError(
                "the LinkedIn session expired or was never signed in",
                prompt=(
                    "Sign in again through the LinkedIn session endpoint. The "
                    "source stays locked until a person does; it never retries "
                    "a dead session."
                ),
            )
        return csrf

    def _lock(
        self,
        state: LinkedInSourceState,
        *,
        reason: str,
        until: datetime | None,
    ) -> None:
        state.lock_reason = reason
        state.locked_until = until.isoformat() if until else None
        state.health = _HEALTH_ALERT
        state.save(self._state_path)
        logger.warning("linkedin source locked: %s (until %s)", reason, until)

    def _lock_blocked(self, state: LinkedInSourceState, *, status: int) -> BlockedError:
        step = min(state.cooldown_step, len(_COOLDOWNS) - 1)
        until = self._clock() + _COOLDOWNS[step]
        state.cooldown_step = step + 1
        self._lock(state, reason=f"http_{status}", until=until)
        return BlockedError(
            f"LinkedIn answered {status}; stopping all calls and cooling down "
            f"until {until.isoformat()}",
            rule="linkedin_blocked",
        )

    def _record_shape_failure(self, state: LinkedInSourceState) -> None:
        state.shape_failures += 1
        state.health = _HEALTH_ALERT
        logger.warning(
            "linkedin source shape failure #%d: the response no longer matches "
            "the templates (edit linkedin_templates.json if the API moved)",
            state.shape_failures,
        )

    async def _pause(self) -> None:
        lo, hi = _PAUSE_RANGE
        await self._sleeper(lo + self._jitter() * (hi - lo))

    # -- search window --------------------------------------------------------

    async def _search_window(
        self,
        browser: LinkedInBrowserLike,
        csrf: str,
        query: JobQuery,
        state: LinkedInSourceState,
    ) -> list[_Card]:
        spec = self._templates.search
        keywords = " ".join(query.keywords)
        workplace = spec["remote_workplace_filter"] if query.remote_only else ""
        cluster_query = spec["query_template"].format(
            keywords=keywords,
            time_range=spec["time_range"],
            workplace_filter=workplace,
        )
        cards: list[_Card] = []
        page_count = int(spec["page_count"])
        for page in range(self._config.max_window_pages):
            if page:
                await self._pause()
            url = (
                f"https://{self._templates.raw['host']}{spec['path']}"
                f"?query={_url_quote(cluster_query)}&start={page * page_count}"
                f"&count={page_count}"
            )
            status, body = await browser.fetch_json(url, csrf=csrf)
            if status in (401,):
                self._lock(state, reason="session_expired", until=None)
                raise NeedsUserActionError(
                    "LinkedIn expired the session mid-search",
                    prompt="Sign in again through the LinkedIn session endpoint.",
                )
            if status in (403, 429):
                raise self._lock_blocked(state, status=status)
            if status >= 500 or status == 0:
                # One internal retry, then the run is transient and over.
                await self._pause()
                status, body = await browser.fetch_json(url, csrf=csrf)
                if status != 200:
                    raise TransientError(f"LinkedIn search answered {status}")
            if status != 200 or not isinstance(body, dict):
                self._record_shape_failure(state)
                state.save(self._state_path)
                raise PermanentError(
                    f"LinkedIn search answered {status} with an unexpected body; "
                    "the templates no longer describe it"
                )
            try:
                page_cards, shape_failures = self._extract_cards(body)
            except _ShapeChangedError:
                self._record_shape_failure(state)
                state.save(self._state_path)
                raise PermanentError(
                    "LinkedIn search answered 200 with a shape the templates "
                    "do not know; refusing to guess"
                ) from None
            for _ in range(shape_failures):
                self._record_shape_failure(state)
            cards.extend(page_cards)
            if len(page_cards) < page_count:
                break
        return cards

    def _extract_cards(self, body: dict[str, Any]) -> tuple[list[_Card], int]:
        spec = self._templates.search
        entities: list[Any] | None = None
        for key in spec["container_keys"]:
            value = body.get(key)
            if isinstance(value, list):
                entities = value
                break
        if entities is None:
            # A 200 whose body matches no known container is the API having
            # moved, not an empty window: say so, loudly.
            raise _ShapeChangedError
        marker = str(spec["card_type_marker"]).lower()
        cards: list[_Card] = []
        failures = 0
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            if marker not in str(entity.get("$type", "")).lower():
                continue
            card = self._map_card(entity)
            if card is None:
                failures += 1
                continue
            cards.append(card)
        return cards, failures

    def _map_card(self, entity: dict[str, Any]) -> _Card | None:
        spec = self._templates.search
        blob = json.dumps(entity)
        job_id = self._first_pattern(spec["id_patterns"], blob)
        title = _text_of(entity.get("title"))
        for required in spec["required_card_fields"]:
            if not _text_of(entity.get(required)):
                return None
        company = _first_text(entity, spec["company_fields"])
        location = _first_text(entity, spec["location_fields"])
        url = _first_text(entity, spec["url_fields"])
        if job_id is None or not title:
            return None
        return _Card(
            job_id=job_id,
            title=title,
            company=company,
            location=location,
            url=_canonical_job_url(job_id, url),
            listed_at=_epoch_ms(entity.get("listedAt")),
        )

    # -- detail fetching ------------------------------------------------------

    async def _fetch_details(
        self,
        browser: LinkedInBrowserLike,
        csrf: str,
        cards: list[_Card],
        state: LinkedInSourceState,
    ) -> list[RawJob]:
        jobs: list[RawJob] = []
        consecutive_shape_failures = 0
        degrade_rest = False
        for index, card in enumerate(cards):
            if index >= self._config.max_detail_fetches or degrade_rest:
                jobs.append(card.to_raw(degraded=True))
                state.seen[card.job_id] = self._clock().isoformat()
                continue
            await self._pause()
            status, body = await self._fetch_detail_once(browser, csrf, card.job_id, state)
            if status != 200 or not isinstance(body, dict):
                state.detail_failures += 1
                jobs.append(card.to_raw(degraded=True))
                state.seen[card.job_id] = self._clock().isoformat()
                continue
            raw = self._map_detail(card.job_id, body, card=card)
            if raw is None:
                consecutive_shape_failures += 1
                self._record_shape_failure(state)
                jobs.append(card.to_raw(degraded=True))
                if consecutive_shape_failures >= _SHAPE_FAILURE_LIMIT:
                    logger.warning(
                        "linkedin source: %d consecutive detail shape failures; "
                        "degrading the rest of this run to cards",
                        consecutive_shape_failures,
                    )
                    degrade_rest = True
            else:
                consecutive_shape_failures = 0
                jobs.append(raw)
            state.seen[card.job_id] = self._clock().isoformat()
        return jobs

    async def _fetch_detail_once(
        self,
        browser: LinkedInBrowserLike,
        csrf: str,
        job_id: str,
        state: LinkedInSourceState,
    ) -> tuple[int, Any]:
        spec = self._templates.detail
        url = f"https://{self._templates.raw['host']}{spec['path_template'].format(job_id=job_id)}"
        status, body = await browser.fetch_json(url, csrf=csrf)
        if status == 401:
            self._lock(state, reason="session_expired", until=None)
            raise NeedsUserActionError(
                "LinkedIn expired the session mid-run",
                prompt="Sign in again through the LinkedIn session endpoint.",
            )
        if status in (403, 429):
            raise self._lock_blocked(state, status=status)
        return status, body

    def _map_detail(
        self, job_id: str, body: dict[str, Any], *, card: _Card | None
    ) -> RawJob | None:
        spec = self._templates.detail
        for required in spec["required_fields"]:
            if required not in body or not _text_of(body.get(required)):
                return None
        description = _text_of(body.get(spec["description_fields"][0]))
        title = _text_of(body.get("title"))
        company = _first_text(body, spec["company_fields"]) or (card.company if card else "")
        return RawJob(
            source=self.name,
            external_id=job_id,
            url=_canonical_job_url(job_id, None),
            title=title,
            description_html="<br>\n".join(
                line for line in description.splitlines() if line.strip()
            ),
            company_raw=company,
            location_raw=card.location if card else None,
            posted_at=_epoch_ms(body.get("listedAt")) or (card.listed_at if card else None),
            tags=(),
            raw={"linkedin_job_id": job_id, "degraded": False},
        )

    # -- small helpers --------------------------------------------------------

    def _job_id_from_url(self, url: str) -> str | None:
        return self._first_pattern(self._templates.search["id_patterns"], url)

    @staticmethod
    def _first_pattern(patterns: list[str], text: str) -> str | None:
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                return match.group(1)
        return None


@dataclass(frozen=True, slots=True)
class _Card:
    """A search-result card: everything known about a posting before its
    detail fetch, and everything kept when that fetch degrades."""

    job_id: str
    title: str
    company: str
    location: str
    url: str
    listed_at: datetime | None

    def to_raw(self, *, degraded: bool) -> RawJob:
        return RawJob(
            source="linkedin",
            external_id=self.job_id,
            url=self.url,
            title=self.title,
            description_html="",
            company_raw=self.company,
            location_raw=self.location or None,
            posted_at=self.listed_at,
            tags=(),
            raw={"linkedin_job_id": self.job_id, "degraded": degraded},
        )


def _text_of(value: Any) -> str:
    """Voyager fields arrive as plain strings or `{"text": ...}` wrappers."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("text", "string"):
            inner = value.get(key)
            if isinstance(inner, str):
                return inner.strip()
    return ""


def _first_text(entity: dict[str, Any], fields: list[str]) -> str:
    for field_name in fields:
        text = _text_of(entity.get(field_name))
        if text:
            return text
    return ""


def _epoch_ms(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and value > 0:
        try:
            return datetime.fromtimestamp(value / 1000, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _canonical_job_url(job_id: str, candidate: str | None) -> str:
    if candidate and "/jobs/view/" in candidate:
        return candidate.split("?")[0]
    return f"https://www.linkedin.com/jobs/view/{job_id}/"


def _url_quote(text: str) -> str:
    from urllib.parse import quote

    return quote(text, safe="")


__all__ = [
    "LinkedInBrowser",
    "LinkedInBrowserLike",
    "LinkedInSource",
    "LinkedInSourceState",
    "LinkedInTemplates",
]
