"""Real browser coverage for Ashby's button-backed choice controls, locally."""

import pytest
from playwright.async_api import async_playwright

from app.domain.ports import FieldKind
from app.infrastructure.ats.ashby import AshbyAdapter

pytestmark = pytest.mark.browser


async def test_no_answer_clicks_no_and_never_submits():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.set_content("""<form onsubmit="window.didSubmit=true;return false">
          <div data-field-path="authorization">
            <label for="authorization">Are you authorized to work?</label>
            <button type="button" data-option="yes" onclick="window.choice='yes'">Yes</button>
            <button type="button" data-option="no" onclick="window.choice='no'">No</button>
            <input type="checkbox" name="authorization">
          </div><button type="submit">Submit Application</button></form>""")
        adapter = AshbyAdapter()
        form = await adapter.extract_form(page, step_index=0)
        assert form.fields[0].kind is FieldKind.RADIO
        await adapter.fill_field(page, form.fields[0], "No")
        assert await page.evaluate("window.choice") == "no"
        assert await page.evaluate("Boolean(window.didSubmit)") is False
        await browser.close()
