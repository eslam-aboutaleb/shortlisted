"""Use cases for resume: variants, tailoring and rendering."""

from app.application.resume.render import (
    RenderResult,
    render_resume_pdf,
)
from app.application.resume.tailoring import TailoringResult, tailor_resume
from app.application.resume.variants import VariantResult, create_resume_variant

__all__ = [
    "RenderResult",
    "TailoringResult",
    "VariantResult",
    "create_resume_variant",
    "render_resume_pdf",
    "tailor_resume",
]
