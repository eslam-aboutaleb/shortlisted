"""Unit tests for the production `BrowserSession` (spec §24, §30).

`PlaywrightBrowserSession` is the seam where the engine stops and real Chromium
starts: the session owns the browser, the adapter owns the vendor's markup, and
nothing else in the system ever sees a page object. The two rules that make that
boundary worth a test are:

* **a filesystem path never crosses it.** The engine names a resume by id; the
  session resolves the id to bytes, writes a scratch file and hands the *path* to
  Playwright internally. A caller must not be able to pass a path in.
* **a field id is resolved to a control, or refused.** `_control` re-reads the
  page when the id is unknown and raises a named `PermanentError` when the page
  genuinely has no such control, rather than typing into whatever happened to be
  focused.

Chromium is replaced by a fake manager and a fake page, so these assert the
session's own logic (launch-once, step numbering, scratch layout, storage
round-trips) rather than Playwright's behaviour.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.config.settings import BrowserSettings
from app.domain.common.errors import PermanentError, TransientError
from app.domain.common.ids import CandidateId, ResumeId, SessionId
from app.domain.ports import (
    ApplicationField,
    ApplicationForm,
    ApplicationStep,
    FieldKind,
    InterruptReason,
    StoredObject,
)
from app.infrastructure.browser.session import PlaywrightBrowserSession, _host

pytestmark = pytest.mark.unit

CANDIDATE = CandidateId("candidate-1")
SESSION = SessionId("session-1")


class _FakeLocator:
    """Just enough of a Playwright locator for the upload path."""

    def __init__(self, page: _FakePage) -> None:
        self._page = page

    @property
    def first(self) -> _FakeLocator:
        return self

    async def count(self) -> int:
        return 1

    async def set_input_files(self, path: str) -> None:
        self._page.uploaded_paths.append(path)
        if self._page.reject_uploads:
            raise TransientError("the vendor's form refused the file")
        # Read the file *inside* the call, not after it: the whole point of the
        # scratch file is that it is gone by the time `upload_resume` returns,
        # so the assertion about its contents can only be made here.
        self._page.uploaded_bytes.append(Path(path).read_bytes())  # noqa: ASYNC240


class _FakePage:
    def __init__(self) -> None:
        self.url = "https://boards.example.test/jobs/1/apply"
        self.uploaded_paths: list[str] = []
        self.uploaded_bytes: list[bytes] = []
        self.screenshots: list[tuple[str, bool]] = []
        self.reject_uploads = False
        self.waited_for: list[str] = []
        self.wait_fails = False

    async def wait_for_function(self, _expression: str, **options: Any) -> None:
        self.waited_for.append(options["arg"])
        if self.wait_fails:
            raise TimeoutError("the form never showed the file")

    def locator(self, _selector: str) -> _FakeLocator:
        return _FakeLocator(self)

    async def bring_to_front(self) -> None:
        pass

    async def screenshot(self, *, path: str, full_page: bool) -> None:
        self.screenshots.append((path, full_page))
        Path(path).write_bytes(b"PNG-BYTES")  # noqa: ASYNC240 - the write is the assertion


class _FakeManager:
    """A `BrowserManager` with the same verbs and no Chromium."""

    def __init__(self) -> None:
        self.is_open = False
        self.page = _FakePage()
        self.launched_for: list[str] = []
        self.navigated: list[str] = []
        self.promoted = 0
        self.closed = 0
        self.user_actions: list[tuple[InterruptReason, str]] = []

    async def launch(self, *, target_host: str) -> None:
        self.is_open = True
        self.launched_for.append(target_host)

    async def navigate(self, url: str) -> None:
        self.navigated.append(url)

    async def promote_to_headed(self) -> None:
        self.promoted += 1

    async def require_user_action(self, reason: InterruptReason, *, prompt: str) -> None:
        self.user_actions.append((reason, prompt))

    async def close(self) -> None:
        self.closed += 1


class _FakeFactory:
    def __init__(self, manager: _FakeManager) -> None:
        self._manager = manager
        self.builds: list[dict[str, Any]] = []

    def build(
        self, *, target_host: str, session_id: SessionId, extra_hosts: set[str] | None = None
    ) -> _FakeManager:
        self.builds.append(
            {"target_host": target_host, "session_id": session_id, "extra_hosts": extra_hosts}
        )
        return self._manager


class _FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {"storage/resume-1": b"%PDF-1.7 resume bytes"}
        self.put_calls: list[dict[str, Any]] = []

    async def get(self, object_id: str, *, owner: CandidateId) -> bytes:
        return self.objects[object_id]

    async def put(
        self, data: bytes, *, content_type: str, owner: CandidateId, prefix: str
    ) -> StoredObject:
        self.put_calls.append(
            {"size": len(data), "content_type": content_type, "owner": owner, "prefix": prefix}
        )
        return StoredObject(
            object_id=f"{prefix}/stored-1",
            size_bytes=len(data),
            content_type=content_type,
            content_hash="hash",
            created_at=datetime.now(UTC),
        )


class _FakeAdapter:
    """An `ATSAdapter` that fills into a dict instead of a page."""

    def __init__(self, form: ApplicationForm) -> None:
        self.form = form
        self.typed: list[tuple[str, str]] = []
        self.can_advance = False
        self.extract_calls: list[int] = []

    async def extract_form(self, _page: Any, *, step_index: int) -> ApplicationForm:
        self.extract_calls.append(step_index)
        return ApplicationForm(step_index=step_index, fields=self.form.fields)

    async def fill_field(self, _page: Any, control: ApplicationField, value: str) -> None:
        self.typed.append((control.field_id, value))

    async def navigate_next(self, _page: Any) -> bool:
        return self.can_advance


def _field(field_id: str) -> ApplicationField:
    return ApplicationField(field_id=field_id, label=field_id, kind=FieldKind.TEXT, required=False)


def _settings(tmp_path: Path) -> BrowserSettings:
    return BrowserSettings(profile_dir=tmp_path / "profile")


def _session(
    tmp_path: Path,
    *,
    form: ApplicationForm | None = None,
    manager: _FakeManager | None = None,
) -> tuple[PlaywrightBrowserSession, _FakeManager, _FakeAdapter, _FakeStorage, _FakeFactory]:
    built_manager = manager or _FakeManager()
    factory = _FakeFactory(built_manager)
    adapter = _FakeAdapter(form or ApplicationForm(step_index=0, fields=(_field("email"),)))
    storage = _FakeStorage()
    session = PlaywrightBrowserSession(
        manager_factory=factory,  # type: ignore[arg-type]
        settings=_settings(tmp_path),
        adapter=adapter,  # type: ignore[arg-type]
        storage=storage,  # type: ignore[arg-type]
        resume_locator=lambda resume_id: _resolve(resume_id),
        owner=CANDIDATE,
        target_host="boards.example.test",
        session_id=SESSION,
    )
    return session, built_manager, adapter, storage, factory


async def _resolve(resume_id: ResumeId) -> str:
    return f"storage/{resume_id}"


class TestConstruction:
    def test_the_manager_is_built_for_the_target_host(self, tmp_path: Path) -> None:
        _, _, _, _, factory = _session(tmp_path)

        assert factory.builds == [
            {
                "target_host": "boards.example.test",
                "session_id": SESSION,
                "extra_hosts": set(),
            }
        ]

    def test_the_session_id_is_reported(self, tmp_path: Path) -> None:
        session, *_ = _session(tmp_path)

        assert session.session_id == SESSION

    def test_a_fresh_session_is_not_attached(self, tmp_path: Path) -> None:
        session, manager, *_ = _session(tmp_path)

        assert session.is_attached is False
        assert manager.is_open is False


class TestNavigate:
    async def test_the_first_navigation_launches_for_the_url_host(self, tmp_path: Path) -> None:
        session, manager, *_ = _session(tmp_path)

        await session.navigate("https://boards.example.test/jobs/1/apply")

        assert manager.launched_for == ["boards.example.test"]
        assert manager.navigated == ["https://boards.example.test/jobs/1/apply"]

    async def test_a_second_navigation_reuses_the_browser(self, tmp_path: Path) -> None:
        """One session, one browser: relaunching would strand the first page."""
        session, manager, *_ = _session(tmp_path)

        await session.navigate("https://boards.example.test/a")
        await session.navigate("https://boards.example.test/b")

        assert manager.launched_for == ["boards.example.test"]
        assert len(manager.navigated) == 2

    async def test_navigating_launches_the_browser(self, tmp_path: Path) -> None:
        session, manager, *_ = _session(tmp_path)

        await session.navigate("https://boards.example.test/jobs/1")

        assert session.is_attached is True
        assert manager.is_open is True


class TestExtractForm:
    async def test_the_extracted_form_is_remembered_for_control_lookup(
        self, tmp_path: Path
    ) -> None:
        session, _, adapter, *_ = _session(tmp_path)

        form = await session.extract_form(step_index=2)

        assert form.step_index == 2
        assert adapter.extract_calls == [2]


class TestFilling:
    async def test_a_known_field_is_filled_from_the_remembered_form(self, tmp_path: Path) -> None:
        session, _, adapter, *_ = _session(tmp_path)
        await session.extract_form(step_index=0)

        await session.fill_field("email", "eslam@example.test")

        assert adapter.typed == [("email", "eslam@example.test")]
        assert adapter.extract_calls == [0], "a known field needs no re-read"

    async def test_an_unknown_field_triggers_one_re_read(self, tmp_path: Path) -> None:
        session, _, adapter, *_ = _session(tmp_path)
        await session.extract_form(step_index=1)

        await session.fill_field("email", "eslam@example.test")

        assert adapter.extract_calls == [1], "re-read keeps the current step, not step 0"

    async def test_a_field_the_page_really_lacks_is_a_named_refusal(self, tmp_path: Path) -> None:
        session, *_ = _session(tmp_path)

        with pytest.raises(PermanentError) as refused:
            await session.fill_field("not_on_this_page", "x")

        assert refused.value.details == {"field_id": "not_on_this_page"}

    async def test_selecting_an_option_fills_through_the_adapter(self, tmp_path: Path) -> None:
        """The adapter owns how a select is set; the session never guesses."""
        session, _, adapter, *_ = _session(tmp_path)

        await session.select_option("email", "eslam@example.test")

        assert adapter.typed == [("email", "eslam@example.test")]

    async def test_a_checkbox_is_filled_with_yes_or_no(self, tmp_path: Path) -> None:
        """A boolean reaches a vendor control as the words it accepts."""
        session, _, adapter, *_ = _session(tmp_path)

        await session.check_checkbox("email", True)
        await session.check_checkbox("email", False)

        assert adapter.typed == [("email", "yes"), ("email", "no")]


class TestNavigateNext:
    async def test_no_next_page_returns_none(self, tmp_path: Path) -> None:
        session, _, adapter, *_ = _session(tmp_path)

        assert await session.navigate_next() is None
        assert adapter.can_advance is False

    async def test_the_next_step_advances_the_step_index(self, tmp_path: Path) -> None:
        session, _, adapter, *_ = _session(tmp_path)
        await session.extract_form(step_index=0)
        adapter.can_advance = True

        step = await session.navigate_next()

        assert isinstance(step, ApplicationStep)
        assert step.index == 1
        assert step.url == "https://boards.example.test/jobs/1/apply"

    async def test_step_numbers_keep_climbing(self, tmp_path: Path) -> None:
        session, _, adapter, *_ = _session(tmp_path)
        await session.extract_form(step_index=3)
        adapter.can_advance = True

        step = await session.navigate_next()

        assert step is not None
        assert step.index == 4


class TestUploadResume:
    async def test_a_resume_is_resolved_by_id_and_streamed_through_a_scratch_file(
        self, tmp_path: Path
    ) -> None:
        """The engine names a resume by id; only the session knows a path."""
        session, manager, *_ = _session(tmp_path)
        await manager.launch(target_host="boards.example.test")

        await session.upload_resume(resume_id=ResumeId("resume-1"))

        uploaded = manager.page.uploaded_paths
        assert len(uploaded) == 1
        assert Path(uploaded[0]).parent == tmp_path / "profile" / "scratch"
        assert manager.page.uploaded_bytes == [b"%PDF-1.7 resume bytes"]

    async def test_the_upload_waits_until_the_form_shows_the_file(self, tmp_path: Path) -> None:
        """Ashby takes the CV in the background: a submit clicked at once says
        "Resume missing", so the session waits for the file's name on the page."""
        session, manager, *_ = _session(tmp_path)
        await manager.launch(target_host="boards.example.test")

        await session.upload_resume(resume_id=ResumeId("resume-1"))

        assert manager.page.waited_for == [Path(manager.page.uploaded_paths[0]).name]

    async def test_a_form_that_never_shows_the_name_does_not_fail_the_upload(
        self, tmp_path: Path
    ) -> None:
        session, manager, *_ = _session(tmp_path)
        await manager.launch(target_host="boards.example.test")
        manager.page.wait_fails = True

        await session.upload_resume(resume_id=ResumeId("resume-1"))

        assert len(manager.page.uploaded_paths) == 1

    async def test_the_uploaded_file_carries_a_document_extension(self, tmp_path: Path) -> None:
        """Ashby silently drops a `.bin` upload, so the name must say it is a PDF."""
        session, manager, *_ = _session(tmp_path)
        await manager.launch(target_host="boards.example.test")

        await session.upload_resume(resume_id=ResumeId("resume-1"))

        assert Path(manager.page.uploaded_paths[0]).suffix == ".pdf"

    @pytest.mark.parametrize(
        ("data", "suffix"),
        [
            (b"%PDF-1.7 x", ".pdf"),
            (b"PK\x03\x04 word", ".docx"),
            (b"\xd0\xcf\x11\xe0 old", ".doc"),
            (b"unknown", ".pdf"),
        ],
    )
    def test_the_extension_is_read_from_the_bytes(self, data: bytes, suffix: str) -> None:
        from app.infrastructure.browser.session import _document_suffix

        assert _document_suffix(data) == suffix

    async def test_the_decrypted_resume_does_not_outlive_the_upload(self, tmp_path: Path) -> None:
        """A CV is decrypted to reach the vendor's file control, so it must not
        remain on disk unencrypted once the control holds it."""
        session, manager, *_ = _session(tmp_path)
        await manager.launch(target_host="boards.example.test")

        await session.upload_resume(resume_id=ResumeId("resume-1"))

        scratch = tmp_path / "profile" / "scratch"
        assert list(scratch.glob("*")) == [], "the scratch file was left behind"
        assert list((tmp_path / "profile").rglob("resume-1*")) == []

    async def test_a_refused_upload_still_leaves_nothing_behind(self, tmp_path: Path) -> None:
        """The cleanup is a `finally`, not the last line: a vendor form that
        rejects the file is exactly when a plaintext resume would be stranded."""
        session, manager, *_ = _session(tmp_path)
        await manager.launch(target_host="boards.example.test")
        manager.page.reject_uploads = True

        with pytest.raises(TransientError):
            await session.upload_resume(resume_id=ResumeId("resume-1"))

        assert list((tmp_path / "profile").rglob("resume-1*")) == []


class TestCaptureState:
    async def test_a_screenshot_is_stored_and_referenced_by_id(self, tmp_path: Path) -> None:
        session, manager, _, storage, _ = _session(tmp_path)
        await manager.launch(target_host="boards.example.test")

        reference = await session.capture_state(label="review")

        assert reference == "screenshots/stored-1"
        assert storage.put_calls[0]["content_type"] == "image/png"
        assert storage.put_calls[0]["prefix"] == "screenshots"
        assert storage.put_calls[0]["owner"] == CANDIDATE

    async def test_the_screenshot_covers_the_whole_page(self, tmp_path: Path) -> None:
        session, manager, *_ = _session(tmp_path)
        await manager.launch(target_host="boards.example.test")

        await session.capture_state(label="review")

        assert manager.page.screenshots[0][1] is True

    async def test_the_screenshot_does_not_outlive_the_capture(self, tmp_path: Path) -> None:
        """A screenshot of an application form is candidate data: it is stored
        through `Storage`, which encrypts it, and never left in the clear."""
        session, manager, _, storage, _ = _session(tmp_path)
        await manager.launch(target_host="boards.example.test")

        await session.capture_state(label="review")

        assert list((tmp_path / "profile").rglob("screenshot-review*")) == []
        assert storage.put_calls[0]["size"] == len(b"PNG-BYTES")

    async def test_a_capture_label_cannot_escape_the_scratch_directory(
        self, tmp_path: Path
    ) -> None:
        """The label reaches a filename, so a crafted or careless one must not
        point the scratch file outside the profile directory."""
        session, manager, *_ = _session(tmp_path)
        await manager.launch(target_host="boards.example.test")

        await session.capture_state(label="../../etc/passwd")

        (path, _full_page) = manager.page.screenshots[0]
        assert Path(path).parent == tmp_path / "profile" / "scratch"
        assert list((tmp_path / "profile").rglob("*passwd*")) == []


class TestUserInteraction:
    async def test_waiting_names_the_reason_it_was_given(self, tmp_path: Path) -> None:
        """The reason is supplied, never inferred: an invented reason would
        mislabel the sample and serve the wrong prompt."""
        session, manager, *_ = _session(tmp_path)
        await manager.launch(target_host="boards.example.test")

        await session.wait_for_user(reason=InterruptReason.CAPTCHA, prompt="Solve the CAPTCHA")

        assert manager.user_actions == [(InterruptReason.CAPTCHA, "Solve the CAPTCHA")]


class TestLifecycle:
    async def test_promoting_to_headed_is_delegated(self, tmp_path: Path) -> None:
        session, manager, *_ = _session(tmp_path)

        await session.promote_to_headed()

        assert manager.promoted == 1

    async def test_closing_is_delegated(self, tmp_path: Path) -> None:
        session, manager, *_ = _session(tmp_path)

        await session.close()

        assert manager.closed == 1


class TestHost:
    def test_the_host_is_read_from_a_full_url(self) -> None:
        assert _host("https://boards.example.test/jobs/1/apply") == "boards.example.test"

    def test_a_url_without_a_host_is_empty(self) -> None:
        """The launch policy needs a host; an unparseable URL must not invent one."""
        assert _host("not a url") == ""
