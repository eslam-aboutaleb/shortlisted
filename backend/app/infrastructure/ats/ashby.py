"""The Ashby ATS adapter (spec §24, §94).

Ashby apply pages live on `*.ashbyhq.com`. Ashby maintains
a `data-testid` on every control, so the adapter promotes
the test-id strategy ahead of placeholder, name and id:
the vendor knowledge is the chain order, centralised in
the class. Extraction, filling and detection are inherited
from `BaseATSAdapter`, so the `ApplicationForm` contract
is the generic one.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from app.domain.ats.form import ApplicationForm, ResolutionStrategy
from app.domain.ports import ApplicationField, FieldKind
from app.infrastructure.ats.base import BaseATSAdapter


class AshbyAdapter(BaseATSAdapter):
    """The adapter for Ashby-hosted application forms."""

    name = "ashby"
    host_patterns = ("ashbyhq.com",)
    capabilities = frozenset({"fill", "navigate"})

    #: Ashby stamps data-testid on every control, so the
    #: test-id strategy is probed before the generic
    #: attributes it would otherwise fall back to.
    SELECTOR_CHAIN = (
        ResolutionStrategy.LABEL,
        ResolutionStrategy.ARIA_ROLE,
        ResolutionStrategy.LABEL_PARTIAL,
        ResolutionStrategy.TEST_ID,
        ResolutionStrategy.PLACEHOLDER,
        ResolutionStrategy.NAME,
        ResolutionStrategy.ID,
    )

    async def extract_form(self, page: Any, *, step_index: int) -> ApplicationForm:
        """Follow the same posting's Application tab before extracting controls."""
        form = await super().extract_form(page, step_index=step_index)
        if form.fields:
            return await self._question_labels(page, form)
        current = urlparse(page.url)
        expected = current.path.rstrip("/") + "/application"
        soup = BeautifulSoup(await page.content(), "html.parser")
        for link in soup.find_all("a", href=True):
            target = urlparse(urljoin(page.url, str(link["href"])))
            if target.netloc == current.netloc and target.path == expected:
                await page.goto(target.geturl(), wait_until="domcontentloaded")
                form = await super().extract_form(page, step_index=step_index)
                return await self._question_labels(page, form)
        return form

    async def _question_labels(self, page: Any, form: ApplicationForm) -> ApplicationForm:
        soup = BeautifulSoup(await page.content(), "html.parser")
        fields = []
        for field in form.fields:
            entry = soup.find(True, attrs={"data-field-path": field.field_id})
            if entry is not None and entry.select("button[data-option]"):
                label = entry.find("label")
                options = tuple(
                    button.get_text(" ", strip=True)
                    for button in entry.select("button[data-option]")
                )
                field = replace(
                    field,
                    label=label.get_text(" ", strip=True) if label else field.label,
                    kind=FieldKind.RADIO,
                    options=options,
                    metadata={**field.metadata, "ashby_button_choice": True},
                )
            fields.append(field)
        return replace(form, fields=tuple(fields))

    async def fill_field(self, page: Any, field: ApplicationField, answer: str) -> None:
        if field.metadata.get("ashby_button_choice"):
            # Generated field ids are opaque; locate by exact attribute values.
            entry = page.locator("[data-field-path]").filter(
                has=page.locator(f'input[name="{field.field_id}"]')
            )
            await entry.get_by_role("button", name=answer, exact=True).click()
            return
        await super().fill_field(page, field, answer)


__all__ = ["AshbyAdapter"]
