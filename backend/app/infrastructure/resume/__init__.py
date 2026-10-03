"""Infrastructure: resume rendering and ATS validation.

`rendering` turns a tailored version's content
blocks into an ATS-safe PDF (Playwright
`page.pdf()`) or DOCX (python-docx);
`ats_validation` re-parses a rendered artifact and
reports every ATS format rule it breaks. Both are
implementation details behind the ports the
application layer defines in
`app.application.resume.render`.
"""

from app.infrastructure.resume.ats_validation import (
    MAX_ARTIFACT_BYTES,
    MAX_PAGES,
    AtsValidationReport,
    safe_artifact_filename,
    validate_ats_artifact,
)
from app.infrastructure.resume.rendering import (
    ATS_SAFE_TEMPLATE,
    PlaywrightResumeRenderer,
    RenderBlock,
    RenderLine,
    build_render_blocks,
    render_resume_docx,
    render_resume_html,
    render_resume_pdf,
)

__all__ = [
    "ATS_SAFE_TEMPLATE",
    "MAX_ARTIFACT_BYTES",
    "MAX_PAGES",
    "AtsValidationReport",
    "PlaywrightResumeRenderer",
    "RenderBlock",
    "RenderLine",
    "build_render_blocks",
    "render_resume_docx",
    "render_resume_html",
    "render_resume_pdf",
    "safe_artifact_filename",
    "validate_ats_artifact",
]
