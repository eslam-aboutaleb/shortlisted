"""The production `BrowserSession` over real Chromium.

The engine drives forms through this session and never
touches a page object: the session owns the browser, the
adapter owns the vendor's markup, and the two meet only
here. Everything the engine hands the session is an
identifier - a URL, a field id, a resume id - because
an identifier is what a review screen can show and a
checkpoint can replay; a filesystem path is none of
those, and never crosses this boundary.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app.config.settings import BrowserSettings
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId, ResumeId, SessionId
from app.domain.ports import (
    ApplicationForm,
    ApplicationStep,
    ATSAdapter,
    InterruptReason,
    Storage,
)
from app.infrastructure.browser.capture import capture_screenshot
from app.infrastructure.browser.manager import (
    BrowserManager,
    BrowserManagerFactory,
)
from app.infrastructure.browser.routes import vendor_asset_hosts

#: Resolves a stored resume to its storage object id.
ResumeLocator = Callable[[ResumeId], Awaitable[str]]


#: A capture label reaches a scratch filename, so anything that is not a plain
#: filename character is folded away. The label is chosen by the engine rather
#: than by a person, but `../` inside a `tempfile` prefix would point the
#: scratch file outside the profile directory.
_UNSAFE_LABEL_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_LABEL_CHARS = 40


def _label_prefix(label: str) -> str:
    cleaned = _UNSAFE_LABEL_CHARS.sub("-", label).strip("-")
    return cleaned[:_MAX_LABEL_CHARS]


_UPLOAD_SETTLE_MS = 15_000


def _document_suffix(data: bytes) -> str:
    """The file extension a stored CV needs, read from its own bytes.

    A vendor form decides whether an upload is a document by the name it
    arrives under: Ashby drops a file called `.bin` without an error, so the
    form reads as "Resume missing" at submit. The bytes say what the file is.
    """
    if data.startswith(b"%PDF"):
        return ".pdf"
    if data.startswith(b"PK\x03\x04"):
        return ".docx"
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        return ".doc"
    return ".pdf"


class PlaywrightBrowserSession:
    """`BrowserSession` over real Chromium, driven by an ATS adapter.

    The adapter does the reading and the filling, because
    it knows what a select or a radio group looks like;
    this class owns the page, the launch, and the storage
    round-trips for the two things that are not form
    controls: the attached resume and the screenshot.
    """

    def __init__(
        self,
        *,
        manager_factory: BrowserManagerFactory,
        settings: BrowserSettings,
        adapter: ATSAdapter,
        storage: Storage,
        resume_locator: ResumeLocator,
        owner: CandidateId,
        target_host: str,
        session_id: SessionId,
    ) -> None:
        self._manager: BrowserManager = manager_factory.build(
            target_host=target_host,
            session_id=session_id,
            extra_hosts=vendor_asset_hosts(target_host),
        )
        self._settings = settings
        self._adapter = adapter
        self._storage = storage
        self._resume_locator = resume_locator
        self._owner = owner
        self._session_id = session_id
        self._last_form: ApplicationForm | None = None

    @property
    def session_id(self) -> SessionId:
        return self._session_id

    @property
    def is_attached(self) -> bool:
        return self._manager.is_open

    @property
    def page(self) -> Any:
        """The live page. Raises until a navigation launched the browser."""
        return self._manager.page

    async def navigate(self, url: str) -> None:
        if not self._manager.is_open:
            await self._manager.launch(target_host=_host(url))
        await self._manager.navigate(url)

    async def extract_form(self, *, step_index: int) -> ApplicationForm:
        form = await self._adapter.extract_form(self.page, step_index=step_index)
        self._last_form = form
        return form

    async def upload_resume(self, *, resume_id: ResumeId) -> None:
        """Attach a stored resume to the page's file control.

        The stored object is resolved by id and streamed through a scratch
        file that exists for the length of this call and no longer: the CV is
        decrypted to reach Playwright, and a decrypted CV left on disk is a CV
        stored unencrypted. The unlink is in a `finally` so an upload that
        refuses to complete leaves nothing behind either. No filesystem path
        ever reaches the engine, the plan, or the vendor's form.
        """
        object_id = await self._resume_locator(resume_id)
        data = await self._storage.get(object_id, owner=self._owner)
        scratch = self._scratch(f"resume-{resume_id}-", _document_suffix(data))
        try:
            scratch.write_bytes(data)
            target = await self._resume_input()
            await target.set_input_files(str(scratch))
            await self._wait_until_shown(scratch.name)
        finally:
            scratch.unlink(missing_ok=True)

    async def _wait_until_shown(self, filename: str) -> None:
        """Give the vendor form time to finish taking the file.

        Ashby uploads the CV in the background after the file control fires:
        a submit clicked straight away reads "Resume missing". The form shows
        the file's name once it holds it, so wait for that, up to a bound. A
        form that never shows the name (another vendor's layout) is not an
        error: the wait ends and the run goes on as before.
        """
        try:
            await self.page.wait_for_function(
                "name => document.body && document.body.innerText.includes(name)",
                arg=filename,
                timeout=_UPLOAD_SETTLE_MS,
            )
        except Exception:  # best-effort settle, never a failure
            return

    async def _resume_input(self) -> Any:
        """The file control that is the resume slot.

        A page with several file inputs has helpers among them (Ashby's
        "autofill from resume" upload comes first in the DOM and is not the
        Resume field), so the input named for a resume wins; a page with one
        input, or none named for it, keeps the first.
        """
        inputs = self.page.locator('input[type="file"]')
        if await inputs.count() > 1:
            for scope in (
                '[data-field-path*="resume" i] input[type="file"]',
                'input[type="file"][id*="resume" i]',
                'input[type="file"][name*="resume" i]',
                'input[type="file"][aria-label*="resume" i]',
            ):
                named = self.page.locator(scope)
                if await named.count() == 1:
                    return named
        return inputs.first

    async def fill_field(self, field_id: str, value: str) -> None:
        control = await self._control(field_id)
        await self._adapter.fill_field(self.page, control, value)

    async def select_option(self, field_id: str, value: str) -> None:
        control = await self._control(field_id)
        await self._adapter.fill_field(self.page, control, value)

    async def check_checkbox(self, field_id: str, checked: bool) -> None:
        control = await self._control(field_id)
        await self._adapter.fill_field(self.page, control, "yes" if checked else "no")

    async def navigate_next(self) -> ApplicationStep | None:
        step_index = (self._last_form.step_index if self._last_form is not None else 0) + 1
        if not await self._adapter.navigate_next(self.page):
            return None
        form = await self.extract_form(step_index=step_index)
        return ApplicationStep(
            index=step_index,
            url=str(self.page.url),
            fields=form.fields,
        )

    async def capture_state(self, *, label: str) -> str:
        """Screenshot the page and store it; return the object reference.

        Chromium writes the screenshot to a scratch file that only exists for
        the length of this call, and the bytes are handed to `Storage` - which
        encrypts them - before it is removed. A screenshot of a form showing a
        CV is candidate data, so it is not left on disk unencrypted.
        """
        scratch = self._scratch(f"screenshot-{_label_prefix(label)}-", ".png")
        try:
            await capture_screenshot(self.page, scratch)
            stored = await self._storage.put(
                scratch.read_bytes(),
                content_type="image/png",
                owner=self._owner,
                prefix="screenshots",
            )
        finally:
            scratch.unlink(missing_ok=True)
        return stored.object_id

    async def promote_to_headed(self) -> None:
        await self._manager.promote_to_headed()

    async def wait_for_user(self, *, reason: InterruptReason, prompt: str) -> None:
        """Pause for the candidate on this session, naming why.

        Every interrupt in this system is discovered from the page - the
        ATS adapter reports the reason it saw, `interrupts` turns that into
        a pause with its own token and its own prompt. This verb is not
        that path: nothing in the engine calls it, so it cannot infer a
        reason from the page and must be told one. It used to hard-code
        `CAPTCHA`, which would have labelled every future
        `USER_INTERVENTIONS` sample `CAPTCHA` and served a
        CAPTCHA-specific prompt to a login wall.

        The reason is required by the port for the same reason: a caller
        that cannot name the interrupt would have to invent one, and an
        invented reason is worse than no sample at all.
        """
        await self._manager.require_user_action(reason, prompt=prompt)

    async def close(self) -> None:
        await self._manager.close()

    # -- helpers --------------------------------------------------------

    async def _control(self, field_id: str) -> Any:
        """The extracted control, re-reading the page when it is not known."""
        form = self._last_form
        if form is None or all(control.field_id != field_id for control in form.fields):
            form = await self.extract_form(step_index=form.step_index if form is not None else 0)
        for control in form.fields:
            if control.field_id == field_id:
                return control
        raise PermanentError(
            "the page has no such control",
            details={"field_id": field_id},
        )

    def _scratch(self, prefix: str, suffix: str) -> Path:
        """A private, uniquely named scratch file inside the profile dir.

        `tempfile` rather than a name derived from the id: a predictable name
        would put the candidate's resume at a path another process on the
        machine could guess, and a name the caller chose could escape the
        scratch directory entirely.
        """
        directory = self._settings.profile_dir / "scratch"
        directory.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=directory)
        os.close(handle)
        return Path(name)


def _host(url: str) -> str:
    from urllib.parse import urlparse

    return urlparse(url).hostname or ""


__all__ = ["PlaywrightBrowserSession", "ResumeLocator"]
