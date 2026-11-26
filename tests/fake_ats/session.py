"""The browser the execution engine drives, plus the doubles around it.

The engine talks to two ports: `BrowserSession` (navigate, fill, upload,
capture) and `ATSAdapter` (vendor knowledge about one site's markup). Neither
exists as a Playwright implementation yet, and the engine needs both at once -
the session hands over the page, the adapter reads it - so this module
provides the pair over the real `BrowserManager`.

It is a *driver*, not a stub. Every `fill_field` goes through the real
`GenericATSAdapter` against a real Chromium page, `upload_resume` really
uploads a file, `capture_state` really screenshots, and the recorder below
keeps the navigation log that proves a resumed run did not walk the form
again. The doubles that *are* fakes are the ones with no business being real
here: the checkpoint table (no Postgres in a browser test) and the state
machine (recording, so the test can assert the exact event sequence the
transition table was asked to apply).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.application.application.interrupts import ExecutionCheckpoint
from app.config.settings import BrowserSettings
from app.domain.application.state_machine import (
    ApplicationEvent,
    ApplicationStatus,
    next_status,
)
from app.domain.common.errors import PermanentError
from app.domain.common.ids import ApplicationId, SessionId
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    ApplicationStep,
    ATSAdapter,
    BrowserSession,
    Event,
    FieldKind,
    InterruptReason,
)
from app.infrastructure.browser.capture import capture_screenshot
from app.infrastructure.browser.manager import BrowserManagerFactory
from tests.fake_ats.server import port_of


class RecordingATSAdapter:
    """The real adapter, plus a read-back of what the page ended up holding.

    The engine fills most fields *through the adapter*, so a harness that only
    watched its own `fill_field` would see a fraction of the form. This
    decorator asks the DOM what each control holds after the adapter typed into
    it, which is the only evidence that a value actually reached the page.

    It conforms to `ATSAdapter` member for member and delegates every one of
    them, so a run may hand either the wrapped vendor adapter or this recorder
    to the engine and get the same behaviour. The recorder is also the only
    place that can count the vendor's submit clicks, which is why the
    submission tests resolve the adapter through it rather than reaching past
    it: two adapters for one page would make "the click happened" untestable.
    """

    def __init__(
        self, adapter: ATSAdapter, read_back: Callable[[str], Awaitable[str]]
    ) -> None:
        self._adapter = adapter
        self._read_back = read_back
        self.typed: list[tuple[str, str]] = []
        #: Vendor submit controls this recorder clicked. A count of clicks on
        #: the vendor's own button, never a count of intents.
        self.submit_calls = 0

    # -- declared surface --------------------------------------------------

    @property
    def name(self) -> str:
        return self._adapter.name

    @property
    def host_patterns(self) -> tuple[str, ...]:
        return self._adapter.host_patterns

    @property
    def capabilities(self) -> frozenset[str]:
        return self._adapter.capabilities

    def can_handle(self, url: str) -> bool:
        return self._adapter.can_handle(url)

    # -- detection ---------------------------------------------------------

    async def detect_application(self, page: Any) -> bool:
        return await self._adapter.detect_application(page)

    async def detect_captcha(self, page: Any) -> bool:
        return await self._adapter.detect_captcha(page)

    async def detect_auth_requirement(self, page: Any) -> InterruptReason | None:
        return await self._adapter.detect_auth_requirement(page)

    async def extract_form(self, page: Any, *, step_index: int) -> ApplicationForm:
        return await self._adapter.extract_form(page, step_index=step_index)

    async def fill_field(self, page: Any, field: ApplicationField, answer: str) -> None:
        await self._adapter.fill_field(page, field, answer)
        self.typed.append((field.field_id, await self._read_back(field.field_id)))

    async def fill_unresolved(
        self, page: Any, field: ApplicationField, answer: str
    ) -> None:
        await self._adapter.fill_unresolved(page, field, answer)
        self.typed.append((field.field_id, await self._read_back(field.field_id)))

    async def navigate_next(self, page: Any) -> bool:
        return await self._adapter.navigate_next(page)

    # -- submission --------------------------------------------------------

    async def submit(self, page: Any) -> bool:
        clicked = await self._adapter.submit(page)
        if clicked:
            self.submit_calls += 1
        return clicked

    async def confirmation_text(self, page: Any) -> str:
        return await self._adapter.confirmation_text(page)

    async def detect_submission(self, page: Any) -> bool:
        return await self._adapter.detect_submission(page)


class PlaywrightBrowserSession:
    """`BrowserSession` over real Chromium, driven by a real ATS adapter.

    The adapter does the reading and filling because it knows what a select or
    a radio group looks like; this class owns the page, the launch and the
    record of what was done to it.
    """

    def __init__(
        self,
        *,
        manager_factory: BrowserManagerFactory,
        settings: BrowserSettings,
        adapter: ATSAdapter,
        target_host: str,
        session_id: SessionId,
        resume_dir: Path,
    ) -> None:
        self._manager = manager_factory.build(
            target_host=target_host, session_id=session_id, extra_hosts=set()
        )
        self._settings = settings
        self._adapter = RecordingATSAdapter(adapter, self._dom_value)
        self._resume_dir = resume_dir
        self._resume_dir.mkdir(parents=True, exist_ok=True)
        #: URLs this harness navigated to on purpose, and every URL the page
        #: actually reached, including the ones a click produced. A resume that
        #: reloads anything shows up in the second list even though the first
        #: stays empty, which is the point of keeping both.
        self.navigation_log: list[str] = []
        self.page_navigations: list[str] = []
        self._watching = False
        #: `(field_id, value)` as the *page* reports it after the fill, which is
        #: what makes a value verifiable once the browser has moved on to the
        #: next step and the control is no longer in the document.
        self.filled: list[tuple[str, str]] = []
        self.uploaded: list[str] = []
        self._typed_by_session: list[tuple[str, str]] = []
        self.screenshots: list[str] = []
        self.waits: list[tuple[InterruptReason, str]] = []
        self._last_form: ApplicationForm | None = None

    # -- page ---------------------------------------------------------------

    @property
    def page(self) -> Any:
        """The live page. Raises until a navigation has launched the browser."""
        return self._manager.page

    @property
    def adapter(self) -> RecordingATSAdapter:
        """The adapter the engine must resolve, wrapped with the read-back.

        The engine and the session must agree on one adapter: the session
        records what it typed and the adapter records what it typed, and both
        records are only complete if it is the same instance.
        """
        return self._adapter

    @property
    def is_open(self) -> bool:
        return self._manager.is_open

    @property
    def scratch_dir(self) -> Path:
        """Where this harness materialises the documents it uploads.

        The only place a stored object ever becomes a real file, and therefore
        the only path a test can compare an uploaded document against: the
        bytes a vendor received have to be readable at exactly the path the
        browser was handed, or "the upload round-tripped" is a claim rather
        than a comparison.
        """
        return self._resume_dir

    # -- BrowserSession -----------------------------------------------------

    async def navigate(self, url: str) -> None:
        if not self._manager.is_open:
            await self._manager.launch(target_host=_host(url))
            self._watch_page()
        self.navigation_log.append(url)
        await self._manager.navigate(url)
        self.page_navigations.append(url)

    async def extract_form(self, *, step_index: int) -> ApplicationForm:
        form = await self._adapter.extract_form(self.page, step_index=step_index)
        self._last_form = form
        return form

    async def fill_field(self, field_id: str, value: str) -> None:
        control = await self._control(field_id)
        if control.kind is FieldKind.UNKNOWN:
            # The engine could not classify this control, and neither can the
            # adapter, which refuses UNKNOWN fields by design. A real session
            # still owns the control: it was extracted by id, so it types it by
            # id. This is the only route by which a value the system does not
            # understand reaches a page, and it is the candidate's own value.
            await self.page.locator(f"#{control.field_id}").fill(value)
        else:
            await self._adapter.fill_field(self.page, control, value)
        self.filled.append((field_id, value))
        self._typed_by_session.append((field_id, await self._dom_value(field_id)))

    async def select_option(self, field_id: str, value: str) -> None:
        control = await self._control(field_id)
        await self._adapter.fill_field(self.page, control, value)
        self.filled.append((field_id, value))

    async def check_checkbox(self, field_id: str, *, checked: bool) -> None:
        control = await self._control(field_id)
        await self._adapter.fill_field(self.page, control, "yes" if checked else "no")
        self.filled.append((field_id, "yes" if checked else "no"))

    async def upload_resume(self, *, resume_id: str) -> None:
        """Attach a stored resume to whatever file control the page shows.

        The stored object is resolved here, by id, so no filesystem path ever
        reaches the engine or the vendor's form - the same reason the port
        takes an id rather than a path.
        """
        path = self._materialize(resume_id)
        await self.page.locator('input[type="file"]').first.set_input_files(str(path))
        self.uploaded.append(resume_id)

    async def navigate_next(self) -> ApplicationStep | None:
        step_index = (self._last_form.step_index if self._last_form else 0) + 1
        if not await self._adapter.navigate_next(self.page):
            return None
        form = await self.extract_form(step_index=step_index)
        return ApplicationStep(
            index=step_index, url=str(self.page.url), fields=form.fields
        )

    async def capture_state(self, *, label: str) -> str:
        reference = f"object://screenshots/{label}.png"
        await capture_screenshot(self.page, self._resume_dir / f"{label}.png")
        self.screenshots.append(reference)
        return reference

    async def promote_to_headed(self) -> None:
        await self._manager.promote_to_headed()

    async def wait_for_user(self, *, reason: InterruptReason, prompt: str) -> None:
        self.waits.append((reason, prompt))

    async def close(self) -> None:
        await self._manager.close()

    # -- helpers ------------------------------------------------------------

    def _watch_page(self) -> None:
        """Record every URL the document reaches, however it got there."""
        if self._watching:
            return
        self._watching = True
        page = self.page
        page.on(
            "framenavigated",
            lambda frame: self._on_navigated(frame, page),  # type: ignore[attr-defined]
        )

    def _on_navigated(self, frame: Any, page: Any) -> None:
        if getattr(frame, "parent_frame", None) is not None:
            return
        if getattr(frame, "url", None) and frame is page.main_frame:
            self.page_navigations.append(frame.url)

    async def _control(self, field_id: str) -> Any:
        """The extracted control, re-reading the page when it is not known."""
        form = self._last_form
        if form is None or all(control.field_id != field_id for control in form.fields):
            form = await self.extract_form(step_index=form.step_index if form else 0)
        for control in form.fields:
            if control.field_id == field_id:
                return control
        raise AssertionError(f"the page has no control {field_id!r}")

    def _materialize(self, resume_id: str) -> Path:
        """Write the stored object a fake ATS can be sent.

        A real `Storage` implementation returns a signed object; the browser
        test only needs a real file with a real name, so the fixture bytes are
        written where the session can reach them.
        """
        path = self._resume_dir / f"{resume_id}.pdf"
        path.write_bytes(b"%PDF-1.4\n% fake resume for a browser test\n")
        return path

    @property
    def typed(self) -> list[tuple[str, str]]:
        """`(field_id, value)` for every control filled, read back from the DOM.

        Includes the values the adapter typed, so a value that was planned and
        recorded but never reached the page fails the suite.
        """
        return self._adapter.typed + self._typed_by_session

    async def value_of(self, field_id: str) -> str:
        """What the page holds right now for a control, read from the live DOM."""
        return await self._dom_value(field_id)

    async def _dom_value(self, field_id: str) -> str:
        """What the page holds for one control, read from the live DOM.

        The lookup is `#<field_id>`, which is what a control with an id answers
        to. A radio *group* has no such element: the extractor names a group
        after the `name` its members share, and the answer lives on whichever
        member is checked - so the fallback is the checked member, and failing
        that the first, which is what the employer will read.

        A name nothing on the page answers to is an error rather than an empty
        string: a read-back that reported "" for a control that is not there
        would let a fill that typed nothing pass as a fill that worked.
        """
        control = self.page.locator(f"#{field_id}")
        if await control.count():
            return str(await control.input_value())
        group = self.page.locator(f'input[name="{field_id}"]')
        members = await group.count()
        if members == 0:
            raise PermanentError(
                "no control on the page answers to this field id",
                details={
                    "field_id": field_id,
                    "url": str(getattr(self.page, "url", "")),
                },
            )
        for index in range(members):
            member = group.nth(index)
            if await member.is_checked():
                return str(await member.input_value())
        return str(await group.first.input_value())


def _host(url: str) -> str:
    from urllib.parse import urlparse

    return urlparse(url).hostname or ""


class SingleSessionFactory:
    """A `BrowserSessionFactory` that hands out one recorded session.

    `opened` is the evidence a mode test needs: a run that was never allowed
    to browse shows zero.
    """

    def __init__(self, session: BrowserSession, *, adapter: ATSAdapter) -> None:
        self._session = session
        self.adapter = adapter
        self.opened = 0

    async def open(self) -> BrowserSession:
        self.opened += 1
        return self._session


class InMemoryCheckpointStore:
    """The checkpoint table, in memory.

    `history` is the point: the browser tests assert the sequence of positions
    the engine wrote, which is how "checkpointed after every step" becomes a
    checkable statement rather than a claim.
    """

    def __init__(self) -> None:
        self.history: list[ExecutionCheckpoint] = []
        self.rows: dict[tuple[str, str], ExecutionCheckpoint] = {}

    async def save(self, checkpoint: ExecutionCheckpoint) -> None:
        self.history.append(checkpoint)
        self.rows[(str(checkpoint.application_id), str(checkpoint.session_id))] = (
            checkpoint
        )

    async def load(
        self, *, application_id: ApplicationId, session_id: SessionId
    ) -> ExecutionCheckpoint | None:
        return self.rows.get((str(application_id), str(session_id)))


@dataclass(slots=True)
class RecordingStateMachine:
    """An `ApplicationStateMachine` that records what it was asked to do.

    It answers from the same table the engine reads, so a passing test also
    proves the two agree. `forge` lets one test hand back a status the table
    would never produce, to prove the engine notices.
    """

    start: ApplicationStatus = ApplicationStatus.DISCOVERED
    statuses: dict[str, ApplicationStatus] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list)
    forge: ApplicationStatus | None = None

    async def transition(
        self, application_id: ApplicationId, event: Event
    ) -> ApplicationStatus:
        current = self.statuses.get(str(application_id), self.start)
        self.events.append(event)
        if self.forge is not None:
            return self.forge
        target = next_status(current, ApplicationEvent(event.value))
        self.statuses[str(application_id)] = target
        return target

    @property
    def applied(self) -> tuple[str, ...]:
        """The events applied, in order, as their table names."""
        return tuple(event.value for event in self.events)


@dataclass(slots=True)
class FakeATSRegistry:
    """Resolves one adapter for every URL, as the real registry's fallback does."""

    adapter: ATSAdapter

    def ats_for(self, url: str) -> ATSAdapter | None:
        """The fallback registry's behaviour: the generic adapter claims nothing."""
        _ = url
        return self.adapter


def browser_settings(profile_dir: Path, *, port: int) -> BrowserSettings:
    """Browser settings for a throwaway profile and the fake ATS port.

    Headless with everything else at its default, and the loopback allowance
    widened to exactly the port under test: the egress guard stays on, so a
    browser test still cannot quietly load a real vendor's site.

    `port` is required and is the port the fake ATS actually bound - read it
    back with `port_of(base_url)`. There is deliberately no default: a default
    is a fixed port, a fixed port is shared by every run that imports it, and
    that is how two browser processes end up fighting over one bind.
    """
    return BrowserSettings(
        user_data_dir=profile_dir.parent,
        profile_dir=profile_dir,
        always_allowed_hosts=["127.0.0.1", "localhost"],
        allowed_local_ports=[str(port)],
        headless=True,
    )


def form_fields(form: ApplicationForm) -> Mapping[str, Any]:
    """`field_id -> field` for a form."""
    return {control.field_id: control for control in form.fields}


def field_ids(fields: Sequence[Any]) -> tuple[str, ...]:
    """The ids of a sequence of fields, in order."""
    return tuple(control.field_id for control in fields)


__all__ = [
    "FakeATSRegistry",
    "InMemoryCheckpointStore",
    "PlaywrightBrowserSession",
    "RecordingATSAdapter",
    "RecordingStateMachine",
    "SingleSessionFactory",
    "browser_settings",
    "field_ids",
    "form_fields",
    "port_of",
]
