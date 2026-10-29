"""Read-only fixture proof through the real Chromium manager and ATS adapter."""

from collections.abc import Awaitable, Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.application.connections.diagnostics import BrowserProbeResult
from app.config.settings import BrowserSettings
from app.domain.common.ids import SessionId
from app.infrastructure.ats.generic import GenericATSAdapter
from app.infrastructure.browser.manager import BrowserManagerFactory

_FIXTURE_HTML = """<!doctype html><html lang="en"><title>Local ATS diagnostic fixture</title>
<form onsubmit="window.__probeSubmissionCount += 1; event.preventDefault()">
<label for="full_name">Full name</label><input id="full_name" name="full_name" required>
<label for="email">Email</label><input id="email" name="email" type="email" required>
<button type="submit">Submit fixture</button></form></html>"""
_VALUES = {"full_name": "Synthetic Applicant", "email": "fixture@example.invalid"}


class NativeBrowserFunctionalProbe:
    def __init__(self, settings: BrowserSettings, *, fixture_html: str = _FIXTURE_HTML) -> None:
        self._settings = settings
        self._fixture_html = fixture_html

    async def run(self, *, authorize: Callable[[], Awaitable[None]]) -> BrowserProbeResult:
        await authorize()
        with TemporaryDirectory(prefix="jobagent-browser-probe-") as directory:
            settings = self._settings.model_copy(
                update={"profile_dir": Path(directory), "headless": True, "slow_mo_ms": 0}
            )
            manager = BrowserManagerFactory(settings).build(
                target_host="diagnostic.invalid", session_id=SessionId(str(uuid4()))
            )
            requests: list[str] = []
            filled = 0
            try:
                await manager.launch(target_host="diagnostic.invalid")
                page = manager.page
                # This diagnostic has no network authority, even for its fixture host.
                await page.route("**/*", lambda route: route.abort())
                page.on("request", lambda request: requests.append(request.method))
                await page.evaluate("window.__probeSubmissionCount = 0")
                await page.set_content(self._fixture_html)
                adapter = GenericATSAdapter()
                form = await adapter.extract_form(page, step_index=0)
                fields = {field.name: field for field in form.fields}
                if set(fields) == set(_VALUES):
                    for name, value in _VALUES.items():
                        await authorize()
                        await adapter.fill_field(page, fields[name], value)
                        if await page.locator(f'input[name="{name}"]').input_value() == value:
                            filled += 1
                await authorize()
                submitted = int(await page.evaluate("window.__probeSubmissionCount || 0"))
                return BrowserProbeResult(
                    success=filled == len(_VALUES) and submitted == 0 and not requests,
                    inspected_fields=len(form.fields),
                    filled_fields=filled,
                    submission_attempts=submitted,
                    external_requests=len(requests),
                )
            finally:
                await manager.close()
