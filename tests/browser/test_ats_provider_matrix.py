"""Forty observed adapter/flow combinations; no inference about live employers."""

import json
from pathlib import Path

import httpx
import pytest
from playwright.async_api import async_playwright
from tests.fake_ats.matrix import SCENARIOS
from tests.fake_ats.server import PLATFORMS, serve_fake_ats

from app.domain.ports import InterruptReason
from app.infrastructure.ats.ashby import AshbyAdapter
from app.infrastructure.ats.greenhouse import GreenhouseAdapter
from app.infrastructure.ats.lever import LeverAdapter
from app.infrastructure.ats.workday import WorkdayAdapter

pytestmark = pytest.mark.browser
ADAPTERS = {
    "greenhouse": GreenhouseAdapter,
    "lever": LeverAdapter,
    "ashby": AshbyAdapter,
    "workday": WorkdayAdapter,
}


@pytest.fixture(scope="module")
def fixture_origin():
    with serve_fake_ats() as origin:
        yield origin


@pytest.fixture(scope="module")
def measurements():
    observed = []
    yield observed
    output = Path(__file__).resolve().parents[2] / "var/ats-capabilities.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(
            {"version": 1, "scope": "synthetic-fixtures-only", "cases": observed},
            indent=2,
        )
    )


@pytest.mark.parametrize("provider", PLATFORMS)
@pytest.mark.parametrize("scenario", SCENARIOS)
async def test_provider_flow(
    provider, scenario, fixture_origin, measurements, tmp_path
):
    adapter = ADAPTERS[provider]()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page()
            await page.goto(f"{fixture_origin}/matrix/{provider}/{scenario}")
            if scenario == "login":
                assert (
                    await adapter.detect_auth_requirement(page)
                    == InterruptReason.LOGIN_REQUIRED
                )
            elif scenario == "otp":
                assert (
                    await adapter.detect_auth_requirement(page)
                    == InterruptReason.OTP_REQUIRED
                )
            elif scenario == "captcha":
                assert await adapter.detect_captcha(page)
            elif scenario in {"success", "ambiguous-submit"}:
                if scenario == "success":
                    form = await adapter.extract_form(page, step_index=0)
                    await adapter.fill_field(
                        page, form.fields[0], "Synthetic Applicant"
                    )
                assert await adapter.submit(page)
                assert await adapter.detect_submission(page) == (scenario == "success")
                async with httpx.AsyncClient() as client:
                    received = (
                        await client.get(f"{fixture_origin}/recorded-submissions")
                    ).json()
                assert received
            elif scenario == "multi-step":
                form = await adapter.extract_form(page, step_index=0)
                await adapter.fill_field(page, form.fields[0], "Synthetic Applicant")
                assert await adapter.navigate_next(page)
                await page.wait_for_url("**/fields/2*")
                second = await adapter.extract_form(page, step_index=1)
                assert second.fields and second.step_index == 1
            elif scenario == "file-upload":
                # The real browser upload mechanism used by the session port;
                # multipart bytes are inspected at the fake employer boundary.
                upload = tmp_path / "synthetic-cv.txt"
                upload.write_text("Synthetic CV fixture only")
                await page.get_by_label("Resume", exact=True).set_input_files(upload)
                assert await adapter.navigate_next(page)
                async with httpx.AsyncClient() as client:
                    events = (
                        await client.get(f"{fixture_origin}/recorded-events")
                    ).json()
                assert "Synthetic CV fixture only" in str(
                    events
                ) or "U3ludGhldGlj" in str(events)
            else:
                form = await adapter.extract_form(page, step_index=0)
                assert len({field.field_id for field in form.fields}) == len(
                    form.fields
                )
                legal = next(
                    field for field in form.fields if field.name == "legal_name"
                )
                preferred = next(
                    field for field in form.fields if field.name == "preferred_name"
                )
                assert legal.required
                assert preferred.required is False
                if scenario == "missing-required":
                    assert legal.current_value is None
                    assert (
                        await page.locator("form").evaluate(
                            "form => form.checkValidity()"
                        )
                        is False
                    )
                    assert await adapter.detect_submission(page) is False
                else:
                    await adapter.fill_field(page, legal, "Legal Name")
                    await adapter.fill_field(page, preferred, "Preferred Name")
                    assert (
                        await page.locator('[name="legal_name"]').input_value()
                        == "Legal Name"
                    )
                    assert (
                        await page.locator('[name="preferred_name"]').input_value()
                        == "Preferred Name"
                    )
                    if scenario == "dynamic-fields":
                        portfolio = next(
                            field for field in form.fields if field.name == "portfolio"
                        )
                        await adapter.fill_field(
                            page, portfolio, "https://example.test/portfolio"
                        )
                        assert (
                            await page.locator("#dynamic").input_value()
                            == "https://example.test/portfolio"
                        )
            measurements.append(
                {"provider": provider, "scenario": scenario, "passed": True}
            )
        finally:
            await browser.close()
