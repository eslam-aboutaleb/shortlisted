"""A failed evidence capture is retried as a read, never replaced with fake bytes."""

from pathlib import Path

import pytest
from playwright.async_api import Error as PlaywrightError

from app.infrastructure.browser.capture import capture_screenshot

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("failure", ["transient", "persistent", "closed"])
async def test_capture_keeps_real_bytes_and_preserves_terminal_errors(
    tmp_path, failure
):
    path = tmp_path / "evidence.png"
    error = PlaywrightError(
        "Target closed"
        if failure == "closed"
        else "Protocol error (Page.captureScreenshot): Unable to capture screenshot"
    )

    class Page:
        def __init__(self):
            self.activations = 0
            self.calls = 0

        async def bring_to_front(self):
            self.activations += 1

        async def screenshot(self, *, path, full_page):
            self.calls += 1
            if self.calls == 1 or failure != "transient":
                raise error
            Path(path).write_bytes(b"actual capture bytes")  # noqa: ASYNC240 - fixture write

    page = Page()
    if failure == "transient":
        await capture_screenshot(page, path)
        assert path.read_bytes() == b"actual capture bytes"
        assert page.calls == 2
    else:
        with pytest.raises(PlaywrightError) as raised:
            await capture_screenshot(page, path)
        assert raised.value is error
        assert not path.exists()
        assert page.calls == (3 if failure == "persistent" else 1)
    assert page.activations == page.calls
