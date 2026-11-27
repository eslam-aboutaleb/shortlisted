"""Infrastructure: resume rendering and ATS validation.

`rendering` turns a tailored version's content
blocks into an ATS-safe PDF (Playwright
`page.pdf()`) or DOCX (python-docx);
`ats_validation` re-parses a rendered artifact and
reports every ATS format rule it breaks;
`ats_verify` re-reads the PDF's text layer with an
independent extractor and verifies contact details,
keyword coverage, date fields, garbled output and
reading order. All are implementation details
behind the ports the application layer defines in
`app.application.resume.render`.
"""

from app.infrastructure.resume.ats_validation import (
    MAX_ARTIFACT_BYTES,
    MAX_PAGES,
    AtsValidationReport,
    ContactVerificationReport,
    DateFieldViolation,
    GarbledViolation,
    KeywordCoverageReport,
    ReadingOrderReport,
    safe_artifact_filename,
    validate_ats_artifact,
)
from app.infrastructure.resume.ats_verify import (
    compute_keyword_coverage,
    detect_garbled_output,
    extract_pdf_text,
    validate_reading_order,
    verify_contact_details,
    verify_date_fields_ascii,
)
from app.infrastructure.resume.rendering import (
    ATS_SAFE_TEMPLATE,
    MAX_VERIFICATION_ITERATIONS,
    PlaywrightResumeRenderer,
    RenderBlock,
    RenderLine,
    RoundTripReport,
    VerifiedPdfRender,
    build_render_blocks,
    render_resume_docx,
    render_resume_html,
    render_resume_pdf,
    render_resume_pdf_verified,
    verify_text_round_trip,
)

__all__ = [
    "ATS_SAFE_TEMPLATE",
    "MAX_ARTIFACT_BYTES",
    "MAX_PAGES",
    "MAX_VERIFICATION_ITERATIONS",
    "AtsValidationReport",
    "ContactVerificationReport",
    "DateFieldViolation",
    "GarbledViolation",
    "KeywordCoverageReport",
    "PlaywrightResumeRenderer",
    "ReadingOrderReport",
    "RenderBlock",
    "RenderLine",
    "RoundTripReport",
    "VerifiedPdfRender",
    "build_render_blocks",
    "compute_keyword_coverage",
    "detect_garbled_output",
    "extract_pdf_text",
    "render_resume_docx",
    "render_resume_html",
    "render_resume_pdf",
    "render_resume_pdf_verified",
    "safe_artifact_filename",
    "validate_ats_artifact",
    "validate_reading_order",
    "verify_contact_details",
    "verify_date_fields_ascii",
    "verify_text_round_trip",
]
