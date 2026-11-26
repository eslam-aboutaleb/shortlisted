"""Skill normalisation and the canonical taxonomy.

Spec §19/§22: skills are normalised to a canonical
taxonomy with an alias map, version-aware, storing both the raw and the
canonical form. A skill the taxonomy does not know routes to a
*proposal* for review rather than being silently invented or dropped.
"""

from __future__ import annotations

import pytest

from app.domain.candidate.skills import (
    SKILL_TAXONOMY_VERSION,
    SkillNormalizer,
    SkillProposal,
    canonical_skill,
    is_known_skill,
)

pytestmark = pytest.mark.unit


class TestCanonicalSkill:
    def test_alias_resolves_to_canonical(self) -> None:
        assert canonical_skill("reactjs") == "react"
        assert canonical_skill("React.js") == "react"
        assert canonical_skill("postgres") == "postgresql"
        assert canonical_skill("gcp") == "google-cloud-platform"

    def test_canonical_name_is_stable(self) -> None:
        assert canonical_skill("python") == "python"
        assert canonical_skill("Python") == "python"

    def test_unknown_skill_returns_none(self) -> None:
        assert canonical_skill("not-a-real-skill-xyz") is None

    def test_empty_and_whitespace(self) -> None:
        assert canonical_skill("") is None
        assert canonical_skill("   ") is None

    def test_version_is_exported(self) -> None:
        assert isinstance(SKILL_TAXONOMY_VERSION, int)
        assert SKILL_TAXONOMY_VERSION >= 1


class TestSkillNormalizer:
    def test_normalize_returns_raw_and_canonical(self) -> None:
        normalizer = SkillNormalizer()
        result = normalizer.normalize("React.js")
        assert result.raw == "React.js"
        assert result.canonical == "react"
        assert result.is_known is True

    def test_unknown_skill_is_flagged_not_dropped(self) -> None:
        normalizer = SkillNormalizer()
        result = normalizer.normalize("Cobol")
        assert result.is_known is False
        assert result.canonical is None
        assert result.raw == "Cobol"

    def test_normalize_is_idempotent(self) -> None:
        normalizer = SkillNormalizer()
        first = normalizer.normalize("FastAPI")
        second = normalizer.normalize(first.canonical or first.raw)
        assert first.canonical == second.canonical

    def test_normalize_many_dedupes(self) -> None:
        normalizer = SkillNormalizer()
        results = normalizer.normalize_many(
            ["Python", "python", "React", "reactjs", "Unknown Skill"]
        )
        canonical = [r.canonical for r in results if r.is_known]
        assert sorted(set(canonical)) == ["python", "react"]

    def test_proposals_collect_unknown_skills(self) -> None:
        normalizer = SkillNormalizer()
        results = normalizer.normalize_many(["Python", "Cobol", "Fortran"])
        proposals = normalizer.proposals(results)
        assert {p.raw for p in proposals} == {"Cobol", "Fortran"}
        assert all(isinstance(p, SkillProposal) for p in proposals)

    def test_proposal_carries_reason(self) -> None:
        normalizer = SkillNormalizer()
        result = normalizer.normalize("Cobol")
        proposal = normalizer.propose(result)
        assert proposal is not None
        assert "not in the taxonomy" in proposal.reason


class TestTaxonomyIntegrity:
    def test_every_alias_maps_to_a_known_canonical(self) -> None:
        from app.domain.candidate.skills import SKILL_ALIASES, SKILL_TAXONOMY

        for alias, canonical in SKILL_ALIASES.items():
            assert canonical in SKILL_TAXONOMY, (
                f"alias {alias!r} -> unknown {canonical!r}"
            )

    def test_no_alias_is_itself_canonical(self) -> None:
        from app.domain.candidate.skills import SKILL_ALIASES, SKILL_TAXONOMY

        overlap = set(SKILL_ALIASES) & set(SKILL_TAXONOMY)
        assert overlap == set(), f"aliases that are also canonical: {overlap}"

    def test_is_known_skill(self) -> None:
        assert is_known_skill("python") is True
        assert is_known_skill("cobol") is False
