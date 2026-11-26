"""ATS PDF verification pipeline (Plan 27).

Each verification function has its own suite: text
extraction (pypdf first, `pdftotext` fallback),
contact-detail survival, keyword coverage with
Unicode normalization, en-dash date fields,
garbled-output markers and the single-column
reading-order heuristic. The `validate_ats_artifact`
integration suite pins the backward-compatible
contract: no context means no verification fields.
The render loop is exercised with a reportlab
stand-in for the Playwright renderer, so the
render-verify-fix cycle runs without Chromium.
"""

from __future__ import annotations

import io
import json
import shutil
from typing import Any

import pytest
from reportlab.pdfgen import canvas

from app.domain.candidate.career import CandidateProfile
from app.domain.common.ids import DEFAULT_CANDIDATE_ID
from app.domain.resume import ContentBlock
from app.infrastructure.resume import rendering
from app.infrastructure.resume.ats_validation import validate_ats_artifact
from app.infrastructure.resume.ats_verify import (
    compute_keyword_coverage,
    detect_garbled_output,
    extract_pdf_text,
    validate_reading_order,
    verify_contact_details,
    verify_date_fields_ascii,
)
from app.infrastructure.resume.rendering import (
    _fix_date_fields,
    render_resume_html,
    render_resume_pdf_verified,
    verify_text_round_trip,
)

pytestmark = pytest.mark.unit

#: The U+FFFD replacement character, used
#: literally in the fixtures below.
REPLACEMENT_CHAR = "�"

#: `pdftotext` is an optional fallback: some CI
#: images and developer machines do not install
#: poppler. Tests that depend on it branch instead
#: of failing.
_HAS_PDFTOTEXT = shutil.which("pdftotext") is not None


def _pdf(lines: list[str], *, pages: int = 1) -> bytes:
    """A real PDF with a text layer, built in-repo."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    for page_index in range(pages):
        y = 780.0
        for line in lines:
            pdf.drawString(72, y, line)
            y -= 14
        if page_index < pages - 1:
            pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _blank_pdf() -> bytes:
    """A real PDF whose pages carry no text at all.

    This is what a scanned page looks like to a text
    extractor: valid PDF, zero extractable characters.
    """
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _profile(
    *,
    email: str = "jane@example.com",
    phone: str | None = "+20 100 123 4567",
    links: tuple[str, ...] = ("https://www.linkedin.com/in/jane-doe",),
) -> CandidateProfile:
    return CandidateProfile(
        candidate_id=DEFAULT_CANDIDATE_ID,
        full_name="Jane Candidate",
        email=email,
        phone=phone,
        links=links,
    )


class TestExtractPdfText:
    def test_extracts_the_text_layer(self) -> None:
        text = extract_pdf_text(_pdf(["Jane Candidate", "Senior Engineer"]))
        assert "Jane Candidate" in text
        assert "Senior Engineer" in text

    def test_a_multi_page_pdf_joins_pages_with_newlines(self) -> None:
        text = extract_pdf_text(_pdf(["Page One"], pages=2))
        assert text.count("Page One") == 2

    def test_an_en_dash_survives_extraction(self) -> None:
        text = extract_pdf_text(_pdf(["2020–2024 Senior Engineer"]))
        assert "2020–2024" in text

    def test_empty_bytes_yield_empty_text(self) -> None:
        assert extract_pdf_text(b"") == ""

    def test_a_non_pdf_yields_empty_text(self) -> None:
        assert extract_pdf_text(b"this is not a pdf") == ""

    def test_a_scanned_pdf_yields_empty_text(self) -> None:
        # No text layer: pypdf reads nothing, and the
        # pdftotext fallback reads nothing too.
        assert extract_pdf_text(_blank_pdf()) == ""

    def test_the_pypdf_failure_falls_back(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.infrastructure.resume import ats_verify

        def _boom(pdf_bytes: bytes) -> str:
            raise RuntimeError("pypdf is broken")

        monkeypatch.setattr(ats_verify, "_extract_with_pypdf", _boom)
        text = ats_verify.extract_pdf_text(_pdf(["Jane Candidate"]))
        if _HAS_PDFTOTEXT:
            assert "Jane Candidate" in text
        else:
            assert text == ""

    def test_prefer_pypdf_false_uses_the_fallback(self) -> None:
        text = extract_pdf_text(_pdf(["Jane Candidate"]), prefer_pypdf=False)
        if _HAS_PDFTOTEXT:
            assert "Jane Candidate" in text
        else:
            assert text == ""


class TestVerifyContactDetails:
    def test_all_present_details_are_found(self) -> None:
        text = "Jane Candidate\njane@example.com\n+20 100 123 4567\nlinkedin.com/in/jane-doe\n"
        report = verify_contact_details(text, _profile())
        assert report.email_found is True
        assert report.phone_found is True
        assert report.linkedin_found is True
        assert report.missing == ()

    def test_email_matching_is_case_insensitive(self) -> None:
        report = verify_contact_details("JANE@EXAMPLE.COM", _profile())
        assert report.email_found is True

    def test_a_missing_email_is_reported(self) -> None:
        report = verify_contact_details("Jane Candidate", _profile())
        assert report.email_found is False
        assert report.missing == ("email", "phone", "linkedin")

    def test_a_phone_matches_on_digits_alone(self) -> None:
        # The PDF prints the number without spacing;
        # the digit sequence is what an ATS keeps.
        report = verify_contact_details("Call +201001234567 now", _profile())
        assert report.phone_found is True
        assert report.missing == ("email", "linkedin")

    def test_a_missing_phone_is_reported(self) -> None:
        report = verify_contact_details("jane@example.com", _profile())
        assert report.phone_found is False
        assert "phone" in report.missing

    def test_a_profile_without_a_phone_is_never_missing_one(self) -> None:
        report = verify_contact_details("jane@example.com", _profile(phone=None))
        assert report.phone_found is False
        assert "phone" not in report.missing

    def test_a_linkedin_url_matches_without_the_scheme(self) -> None:
        report = verify_contact_details("LinkedIn: linkedin.com/in/jane-doe", _profile())
        assert report.linkedin_found is True

    def test_a_missing_linkedin_is_reported(self) -> None:
        report = verify_contact_details("jane@example.com", _profile())
        assert report.linkedin_found is False
        assert "linkedin" in report.missing

    def test_a_profile_without_linkedin_is_never_missing_one(self) -> None:
        report = verify_contact_details("jane@example.com", _profile(links=()))
        assert report.linkedin_found is False
        assert "linkedin" not in report.missing


class TestComputeKeywordCoverage:
    def test_full_coverage(self) -> None:
        report = compute_keyword_coverage(
            "Senior Python engineer with Docker",
            ["python", "docker"],
        )
        assert report.coverage_ratio == 1.0
        assert report.matched_keywords == ("python", "docker")
        assert report.missing_keywords == ()
        assert report.total_keywords == 2

    def test_zero_coverage(self) -> None:
        report = compute_keyword_coverage("Senior engineer", ["python", "docker"])
        assert report.coverage_ratio == 0.0
        assert report.matched_keywords == ()
        assert report.missing_keywords == ("python", "docker")

    def test_partial_coverage(self) -> None:
        report = compute_keyword_coverage(
            "Python developer",
            ["python", "docker", "kubernetes"],
        )
        assert report.coverage_ratio == pytest.approx(1 / 3)
        assert report.matched_keywords == ("python",)
        assert report.missing_keywords == ("docker", "kubernetes")

    def test_matching_uses_word_boundaries(self) -> None:
        # "java" must not cover "javascript".
        report = compute_keyword_coverage("javascript developer", ["java"])
        assert report.matched_keywords == ()
        assert report.missing_keywords == ("java",)

    def test_a_typographic_apostrophe_is_normalized(self) -> None:
        # LaTeX-style U+2019 on the keyword side, ASCII on the text side.
        report = compute_keyword_coverage("python's ecosystem", ["Python’s"])
        assert report.matched_keywords == ("Python’s",)

    def test_an_en_dash_keyword_matches_an_ascii_hyphen(self) -> None:
        report = compute_keyword_coverage("2020-2024 Senior Engineer", ["2020–2024"])
        assert report.matched_keywords == ("2020–2024",)

    def test_an_em_dash_keyword_matches_a_double_hyphen(self) -> None:
        report = compute_keyword_coverage("2024--2025", ["2024—2025"])
        assert report.matched_keywords == ("2024—2025",)

    def test_nfc_normalization_matches_decomposed_input(self) -> None:
        import unicodedata

        decomposed = unicodedata.normalize("NFD", "café")
        report = compute_keyword_coverage("café", [decomposed])
        assert report.matched_keywords == (decomposed,)

    def test_a_multi_word_keyword_matches_across_a_line_break(self) -> None:
        report = compute_keyword_coverage("machine\nlearning engineer", ["machine learning"])
        assert report.matched_keywords == ("machine learning",)

    def test_duplicate_keywords_are_counted_once(self) -> None:
        report = compute_keyword_coverage("Python", ["python", "Python", "python"])
        assert report.total_keywords == 1
        assert report.coverage_ratio == 1.0

    def test_blank_keywords_are_skipped(self) -> None:
        report = compute_keyword_coverage("Python", ["python", "   ", ""])
        assert report.total_keywords == 1

    def test_an_empty_keyword_list_has_no_coverage_to_measure(self) -> None:
        report = compute_keyword_coverage("Python", [])
        assert report.coverage_ratio == 0.0
        assert report.total_keywords == 0

    def test_empty_pdf_text_covers_nothing(self) -> None:
        report = compute_keyword_coverage("", ["python"])
        assert report.coverage_ratio == 0.0
        assert report.missing_keywords == ("python",)

    def test_normalize_false_is_case_sensitive(self) -> None:
        report = compute_keyword_coverage("python", ["Python"], normalize=False)
        assert report.matched_keywords == ()
        assert report.missing_keywords == ("Python",)

    def test_normalize_false_still_matches_exact_text(self) -> None:
        report = compute_keyword_coverage("Python", ["Python"], normalize=False)
        assert report.matched_keywords == ("Python",)


class TestVerifyDateFieldsAscii:
    def test_ascii_hyphen_ranges_are_clean(self) -> None:
        assert verify_date_fields_ascii("2020-2024 Senior Engineer") == []

    def test_an_en_dash_range_is_a_violation(self) -> None:
        text = "Experience\n2020–2024 Senior Engineer\n"
        violations = verify_date_fields_ascii(text)
        assert len(violations) == 1
        violation = violations[0]
        assert violation.violation_type == "en_dash"
        assert violation.position == len("Experience\n")
        assert violation.line_excerpt == "2020–2024 Senior Engineer"

    def test_a_bare_year_with_a_dangling_en_dash_is_a_violation(self) -> None:
        violations = verify_date_fields_ascii("2020– present")
        assert len(violations) == 1
        assert violations[0].violation_type == "bare_year"
        assert violations[0].line_excerpt == "2020– present"

    def test_every_violation_is_reported_in_order(self) -> None:
        text = "2020–2024\n2018–2019\n2022–"
        violations = verify_date_fields_ascii(text)
        assert [violation.violation_type for violation in violations] == [
            "en_dash",
            "en_dash",
            "bare_year",
        ]
        assert [violation.position for violation in violations] == sorted(
            violation.position for violation in violations
        )

    def test_spaces_around_the_en_dash_still_count(self) -> None:
        violations = verify_date_fields_ascii("2020 – 2024")
        assert len(violations) == 1
        assert violations[0].violation_type == "en_dash"

    def test_empty_text_is_clean(self) -> None:
        assert verify_date_fields_ascii("") == []


class TestDetectGarbledOutput:
    def test_a_cid_marker_is_a_violation(self) -> None:
        violations = detect_garbled_output("Name (cid:123) Candidate")
        assert len(violations) == 1
        violation = violations[0]
        assert violation.marker == "(cid:123)"
        assert violation.position == len("Name ")
        assert "Name (cid:123) Candidate" in violation.context

    def test_a_replacement_character_is_a_violation(self) -> None:
        text = "Cairo " + REPLACEMENT_CHAR + " Egypt"
        violations = detect_garbled_output(text)
        assert len(violations) == 1
        assert violations[0].marker == REPLACEMENT_CHAR
        assert violations[0].position == len("Cairo ")

    def test_every_marker_is_reported_in_order(self) -> None:
        text = REPLACEMENT_CHAR + " (cid:1) then " + REPLACEMENT_CHAR + " and (cid:99)"
        violations = detect_garbled_output(text)
        assert [violation.marker for violation in violations] == [
            REPLACEMENT_CHAR,
            "(cid:1)",
            REPLACEMENT_CHAR,
            "(cid:99)",
        ]

    def test_clean_text_has_no_violations(self) -> None:
        assert detect_garbled_output("Jane Candidate, Cairo") == []

    def test_empty_text_has_no_violations(self) -> None:
        assert detect_garbled_output("") == []


class TestLigatureSubstitution:
    """A font with a broken ligature map: the text looks like text."""

    # Lines as pdftotext and pypdf both read a real CV whose Carlito
    # ligature glyphs had the wrong ToUnicode entries.
    GARBLED = (
        "Senior AI/Fullstack Engineer with 5+ years of soJware engineering, "
        "specializing in producMon-grade GenAI applicaMons and agenMc "
        "architectures. ProRcient in Python; deployed on a pla`orm with "
        "workZows and pa[erns."
    )

    def test_swapped_ligatures_are_reported_as_words(self) -> None:
        markers = {violation.marker for violation in detect_garbled_output(self.GARBLED)}
        assert {
            "soJware",
            "producMon",
            "applicaMons",
            "agenMc",
            "ProRcient",
            "pla`orm",
            "workZows",
            "pa[erns",
        } <= markers

    def test_the_repaired_text_is_clean(self) -> None:
        repaired = (
            "Senior AI/Fullstack Engineer with 5+ years of software engineering, "
            "specializing in production-grade GenAI applications and agentic "
            "architectures. Proficient in Python; deployed on a platform with "
            "workflows and patterns."
        )
        assert detect_garbled_output(repaired) == []

    def test_technology_names_with_inner_capitals_are_not_flagged(self) -> None:
        text = "GitHub PostgreSQL AsyncIO WebSockets ChromaDB LangChain LiteLLM FastAPI RAGAS CI/CD"
        assert detect_garbled_output(text) == []

    def test_a_symbol_between_letters_is_reported_even_for_an_unknown_word(self) -> None:
        violations = detect_garbled_output("A zebra`ish word")
        assert [violation.marker for violation in violations] == ["zebra`ish"]


class TestValidateReadingOrder:
    def test_single_column_text_is_valid(self) -> None:
        report = validate_reading_order("Jane Candidate\nSenior Engineer\nCairo, Egypt\n")
        assert report.valid is True
        assert report.issues == ()

    def test_a_tab_merged_line_is_an_issue(self) -> None:
        report = validate_reading_order("Name\tJane Candidate")
        assert report.valid is False
        assert len(report.issues) == 1
        assert "tab" in report.issues[0]

    def test_a_wide_gap_merged_line_is_an_issue(self) -> None:
        report = validate_reading_order("Name   Jane Candidate")
        assert report.valid is False
        assert len(report.issues) == 1
        assert "gap" in report.issues[0]

    def test_blank_lines_are_ignored(self) -> None:
        report = validate_reading_order("Jane\n\n\nCandidate")
        assert report.valid is True

    def test_empty_text_is_valid(self) -> None:
        report = validate_reading_order("")
        assert report.valid is True
        assert report.issues == ()

    def test_rtl_text_is_valid(self) -> None:
        # Arabic script with ordinary single spaces must
        # not be mistaken for merged columns.
        report = validate_reading_order("محمد أحمد\nالقاهرة، مصر\n")
        assert report.valid is True
        assert report.issues == ()


class TestValidateAtsArtifactVerification:
    def test_without_context_the_verification_fields_stay_none(self) -> None:
        report = validate_ats_artifact(_pdf(["Jane Candidate"]))
        assert report.contact_verification is None
        assert report.keyword_coverage is None
        assert report.date_field_violations is None
        assert report.garbled_violations is None
        assert report.reading_order is None
        # The format verdict is unchanged.
        assert report.valid is True

    def test_with_context_the_artifact_is_verified(self) -> None:
        pdf_bytes = _pdf(
            [
                "Jane Candidate",
                "jane@example.com",
                "+20 100 123 4567",
                "linkedin.com/in/jane-doe",
                "python docker",
                "2020–2024 Senior Engineer",
            ]
        )
        report = validate_ats_artifact(
            pdf_bytes,
            posting_keywords=["python", "docker", "kubernetes"],
            profile=_profile(),
        )
        assert report.contact_verification is not None
        assert report.contact_verification.email_found is True
        assert report.contact_verification.phone_found is True
        assert report.contact_verification.linkedin_found is True
        assert report.contact_verification.missing == ()
        assert report.keyword_coverage is not None
        assert report.keyword_coverage.coverage_ratio == pytest.approx(2 / 3)
        assert "kubernetes" in report.keyword_coverage.missing_keywords
        assert report.date_field_violations is not None
        assert len(report.date_field_violations) == 1
        assert report.date_field_violations[0].violation_type == "en_dash"
        assert report.garbled_violations is not None
        assert report.garbled_violations == ()
        assert report.reading_order is not None
        assert report.reading_order.valid is True

    def test_verification_never_changes_the_format_verdict(self) -> None:
        # The en-dash date field is a verification
        # finding, not a format rule: `valid` stays
        # the format verdict for backward compatibility.
        pdf_bytes = _pdf(["2020–2024 Senior Engineer"])
        report = validate_ats_artifact(
            pdf_bytes,
            posting_keywords=["python"],
            profile=_profile(),
        )
        assert report.valid is True
        assert report.date_field_violations is not None
        assert report.date_field_violations

    def test_a_non_pdf_is_not_verified(self) -> None:
        report = validate_ats_artifact(
            b"not a pdf",
            posting_keywords=["python"],
            profile=_profile(),
        )
        assert report.contact_verification is None
        assert report.keyword_coverage is None

    def test_the_report_dict_carries_the_verification_fields(self) -> None:
        pdf_bytes = _pdf(["Jane Candidate", "jane@example.com"])
        report = validate_ats_artifact(
            pdf_bytes,
            posting_keywords=["python"],
            profile=_profile(),
        )
        as_dict: dict[str, Any] = report.as_dict()
        assert as_dict["contact_verification"] is not None
        assert as_dict["contact_verification"]["email_found"] is True
        assert as_dict["keyword_coverage"] is not None
        assert as_dict["date_field_violations"] is not None
        assert as_dict["garbled_violations"] is not None
        assert as_dict["reading_order"] is not None
        # JSON-safe: the version row stores this dict.
        json.dumps(as_dict)

    def test_the_report_dict_without_context_has_null_fields(self) -> None:
        report = validate_ats_artifact(_pdf(["Jane Candidate"]))
        as_dict = report.as_dict()
        assert as_dict["contact_verification"] is None
        assert as_dict["keyword_coverage"] is None
        assert as_dict["date_field_violations"] is None
        assert as_dict["garbled_violations"] is None
        assert as_dict["reading_order"] is None


class TestFixDateFields:
    def test_an_en_dash_range_is_rewritten(self) -> None:
        block = ContentBlock(id="exp", text="2020–2024 Senior Engineer")
        fixed, count = _fix_date_fields((block,))
        assert count == 1
        assert fixed[0].text == "2020-2024 Senior Engineer"
        # The source block is never mutated.
        assert block.text == "2020–2024 Senior Engineer"

    def test_a_bare_year_is_rewritten(self) -> None:
        block = ContentBlock(id="exp", text="2020– present")
        fixed, count = _fix_date_fields((block,))
        assert count == 1
        assert fixed[0].text == "2020- present"

    def test_spaces_around_the_en_dash_are_collapsed(self) -> None:
        block = ContentBlock(id="exp", text="2020 – 2024")
        fixed, count = _fix_date_fields((block,))
        assert count == 1
        assert fixed[0].text == "2020-2024"

    def test_clean_blocks_are_returned_unchanged(self) -> None:
        block = ContentBlock(id="exp", text="2020-2024 Senior Engineer")
        fixed, count = _fix_date_fields((block,))
        assert count == 0
        assert fixed[0] is block


class TestRenderResumePdfVerified:
    async def _render(
        self,
        blocks: tuple[ContentBlock, ...],
        monkeypatch: pytest.MonkeyPatch,
    ) -> Any:
        async def _fake_render(
            blocks: tuple[ContentBlock, ...],
            *,
            title: str = "Resume",
        ) -> bytes:
            buffer = io.BytesIO()
            pdf = canvas.Canvas(buffer)
            y = 780.0
            for block in blocks:
                for line in block.text.splitlines():
                    pdf.drawString(72, y, line)
                    y -= 14
            pdf.save()
            return buffer.getvalue()

        monkeypatch.setattr(rendering, "render_resume_pdf", _fake_render)
        return await render_resume_pdf_verified(blocks)

    async def test_a_clean_render_verifies_in_one_pass(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = (ContentBlock(id="exp", text="2020-2024 Senior Engineer"),)
        result = await self._render(blocks, monkeypatch)
        assert result.iterations == 1
        assert result.date_fixes_applied == 0
        assert result.report.valid is True
        assert "2020-2024" in extract_pdf_text(result.pdf_bytes)

    async def test_an_en_dash_date_field_is_auto_fixed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = (ContentBlock(id="exp", text="2020–2024 Senior Engineer"),)
        result = await self._render(blocks, monkeypatch)
        assert result.iterations == 2
        assert result.date_fixes_applied == 1
        text = extract_pdf_text(result.pdf_bytes)
        assert "2020-2024" in text
        assert "–" not in text

    async def test_the_loop_is_bounded_by_max_iterations(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # "2020–2024–2028" yields one fixable range per
        # pass, so the loop needs every allowed pass.
        blocks = (ContentBlock(id="exp", text="2020–2024–2028"),)
        result = await self._render(blocks, monkeypatch)
        assert result.iterations == 3
        assert result.date_fixes_applied == 2
        assert "2020-2024-2028" in extract_pdf_text(result.pdf_bytes)

    async def test_unfixable_violations_stop_the_loop_early(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A renderer that re-introduces the en-dash no
        # matter what the blocks say: the second pass
        # finds nothing left to fix in the source and
        # stops instead of spinning.
        async def _stubborn_render(
            blocks: tuple[ContentBlock, ...],
            *,
            title: str = "Resume",
        ) -> bytes:
            buffer = io.BytesIO()
            pdf = canvas.Canvas(buffer)
            pdf.drawString(72, 780.0, "2020–2024")
            pdf.save()
            return buffer.getvalue()

        monkeypatch.setattr(rendering, "render_resume_pdf", _stubborn_render)
        blocks = (ContentBlock(id="exp", text="2020–2024"),)
        result = await render_resume_pdf_verified(blocks)
        assert result.iterations == 2
        assert result.date_fixes_applied == 1

    async def test_max_iterations_below_one_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocks = (ContentBlock(id="exp", text="Senior Engineer"),)
        with pytest.raises(ValueError):
            await render_resume_pdf_verified(blocks, max_iterations=0)


class TestTextRoundTrip:
    def test_identical_text_matches_regardless_of_layout(self) -> None:
        blocks = (
            ContentBlock(id="exp", heading="Experience", text="- Built production-grade software"),
        )
        report = verify_text_round_trip(
            blocks, "Resume\nExperience\n \u2022 Built production-\ngrade software", title="Resume"
        )
        assert report.matches
        assert report.missing == () and report.unexpected == ()

    def test_a_garbled_word_is_reported_on_both_sides(self) -> None:
        blocks = (ContentBlock(id="exp", text="Built production software"),)
        report = verify_text_round_trip(blocks, "Built producMon soJware", title="Resume")
        assert not report.matches
        assert report.missing == ("production", "software")
        assert report.unexpected == ("producmon", "sojware")
        assert report.missing_count == 2

    def test_a_dropped_word_is_reported(self) -> None:
        blocks = (ContentBlock(id="exp", text="Built the service"),)
        report = verify_text_round_trip(blocks, "Built service", title="Resume")
        assert report.missing == ("the",)

    def test_the_template_turns_ligatures_off(self) -> None:
        html = render_resume_html((ContentBlock(id="exp", text="Software"),))
        assert "font-variant-ligatures: none" in html
