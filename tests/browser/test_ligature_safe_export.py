"""The exported PDF's text layer reads back as the source text.

A font with a bad ligature map makes `ti`, `fi`, `ft` extract as other
letters (`producMon`, `ProRcient`), which an ATS cannot match. This renders
a ligature-heavy CV with the real Chromium renderer and reads it back with
both extractors the repo ships, so the property is checked on a real PDF,
not on a stub.
"""

from __future__ import annotations

import pytest

from app.domain.resume import ContentBlock
from app.infrastructure.resume.ats_verify import detect_garbled_output, extract_pdf_text
from app.infrastructure.resume.rendering import render_resume_pdf_verified

pytestmark = pytest.mark.browser

_LIGATURE_TEXT = (
    "Senior AI Engineer with production-grade software experience\n"
    "- Designed agentic workflows and a platform for ticketing, classified by field\n"
    "- Proficient in orchestration, evaluation, authentication and efficient patterns\n"
    "- Shipped official first-class offline benefits, effort and traffic tools"
)


@pytest.mark.asyncio
async def test_ligature_words_survive_the_real_export() -> None:
    blocks = (
        ContentBlock(id="head", text="Jane Candidate\nSenior AI Engineer"),
        ContentBlock(id="exp", heading="Experience", text=_LIGATURE_TEXT),
    )
    result = await render_resume_pdf_verified(blocks, title="Jane Candidate")

    text = extract_pdf_text(result.pdf_bytes)
    for word in (
        "production-grade",
        "software",
        "workflows",
        "platform",
        "Proficient",
        "efficient",
    ):
        assert word in text, f"{word!r} did not survive extraction"
    assert detect_garbled_output(text) == []
    assert result.round_trip is not None
    assert result.round_trip.matches, result.round_trip
