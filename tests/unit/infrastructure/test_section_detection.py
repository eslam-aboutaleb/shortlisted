"""CV section detection.

Sub-plan 2.1.5: a rule-based heading classifier labels each
block of a CV with a section and a confidence. Unrecognized
layouts are handed to the LLM, but the rule layer must carry
the common shapes on its own.
"""

from __future__ import annotations

import pytest

from app.infrastructure.crypto.section_detection import (
    SectionClassifier,
    SectionLabel,
    classify_blocks,
)

pytestmark = pytest.mark.unit


class TestSectionClassifier:
    def setup_method(self) -> None:
        self.classifier = SectionClassifier()

    @pytest.mark.parametrize(
        ("heading", "expected"),
        [
            ("experience", SectionLabel.EXPERIENCE),
            ("work experience", SectionLabel.EXPERIENCE),
            ("employment history", SectionLabel.EXPERIENCE),
            ("professional experience", SectionLabel.EXPERIENCE),
            ("summary", SectionLabel.SUMMARY),
            ("professional summary", SectionLabel.SUMMARY),
            ("about", SectionLabel.SUMMARY),
            ("skills", SectionLabel.SKILLS),
            ("technical skills", SectionLabel.SKILLS),
            ("competencies", SectionLabel.SKILLS),
            ("education", SectionLabel.EDUCATION),
            ("projects", SectionLabel.PROJECTS),
            ("certifications", SectionLabel.CERTIFICATIONS),
            ("certificates", SectionLabel.CERTIFICATIONS),
            ("languages", SectionLabel.LANGUAGES),
            ("contact", SectionLabel.CONTACT),
            ("contact information", SectionLabel.CONTACT),
        ],
    )
    def test_known_headings(self, heading: str, expected: SectionLabel) -> None:
        result = self.classifier.classify_heading(heading)
        assert result.label is expected
        assert result.confidence >= 0.9

    def test_unknown_heading_is_unclassified(self) -> None:
        result = self.classifier.classify_heading("misc notes")
        assert result.label is SectionLabel.UNKNOWN
        assert result.confidence < 0.5

    def test_heading_matching_is_case_and_punct_insensitive(self) -> None:
        result = self.classifier.classify_heading("WORK  EXPERIENCE!")
        assert result.label is SectionLabel.EXPERIENCE

    def test_confidence_is_bounded(self) -> None:
        for heading in ("experience", "zzz", ""):
            result = self.classifier.classify_heading(heading)
            assert 0.0 <= result.confidence <= 1.0


class TestClassifyBlocks:
    def test_labels_each_block(self) -> None:
        blocks = [
            "SUMMARY\nExperienced engineer",
            "EXPERIENCE\nSenior Engineer at Acme",
            "SKILLS\nPython, FastAPI",
        ]
        results = classify_blocks(blocks)
        assert [r.label for r in results] == [
            SectionLabel.SUMMARY,
            SectionLabel.EXPERIENCE,
            SectionLabel.SKILLS,
        ]

    def test_block_without_heading_is_unclassified(self) -> None:
        results = classify_blocks(["just some text with no heading"])
        assert results[0].label is SectionLabel.UNKNOWN

    def test_confidence_reflects_heading_strength(self) -> None:
        results = classify_blocks(["EXPERIENCE\n...", "random text"])
        assert results[0].confidence > results[1].confidence

    def test_empty_block_list(self) -> None:
        assert classify_blocks([]) == []

    def test_synthetic_layouts(self) -> None:
        """Five real-world CV shapes: every *headed* block classifies."""
        layouts = {
            "classic": [
                "PROFESSIONAL SUMMARY\n5 years of Python",
                "WORK EXPERIENCE\nSenior Engineer",
                "EDUCATION\nBSc Computer Science",
                "SKILLS\nPython, FastAPI, GCP",
            ],
            "minimal": [
                "SUMMARY\nEngineer",
                "EXPERIENCE\nEngineer at Acme",
                "SKILLS\nPython",
            ],
            "verbose": [
                "CONTACT INFORMATION\njohn@example.com",
                "PROFESSIONAL EXPERIENCE\nLead at Acme",
                "TECHNICAL SKILLS\nPython",
                "CERTIFICATIONS\nAWS SA",
                "LANGUAGES\nEnglish, Arabic",
            ],
            "projects_first": [
                "PROJECTS\nRAG chatbot",
                "EXPERIENCE\nEngineer",
                "EDUCATION\nBSc",
            ],
            "mixed_case": [
                "Work Experience\nEngineer",
                "Technical Skills\nPython",
            ],
        }
        for name, blocks in layouts.items():
            results = classify_blocks(blocks)
            labels = [r.label for r in results]
            assert SectionLabel.UNKNOWN not in labels, f"{name}: {labels}"

    def test_unheaded_name_block_is_unknown(self) -> None:
        """A bare name+email block has no heading and stays UNKNOWN."""
        results = classify_blocks(["John Doe\njohn@example.com"])
        assert results[0].label is SectionLabel.UNKNOWN
