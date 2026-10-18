"""Capture actual browser evidence with bounded recovery of compositor failures."""

import asyncio
from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError


async def capture_screenshot(page: Any, path: Path) -> None:
    """Activate the current tab and retry only Chromium's transient capture refusal.

    A fresh headed window can have no composited surface immediately after a
    handoff. Retrying this read cannot repeat a form action. Other errors and a
    persistent refusal still propagate; no evidence is manufactured or omitted.
    """
    for attempt in range(3):
        try:
            await page.bring_to_front()
            await page.screenshot(path=str(path), full_page=True)
            return
        except PlaywrightError as exc:
            if attempt == 2 or not (
                "Page.captureScreenshot" in str(exc) and "Unable to capture screenshot" in str(exc)
            ):
                raise
            await asyncio.sleep(0.1 * (attempt + 1))
