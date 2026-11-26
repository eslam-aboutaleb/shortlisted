"""Canonical candidate profile schema, validation and migration.

Plan 30: the canonical profile is the single shape every consumer
reads. These tests pin the schema (construction, immutability,
lossless serialisation), the skill and experience-level additions,
the migration from the extraction-result profile, and the
validation gate.
"""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime

import pytest

from app.domain.candidate.career import (
    CandidateProfile as CareerCandidateProfile,
)
from app.domain.candidate.career import (
    migrate_career_profile_to_candidate_profile,
)
from app.domain.candidate.experience import ExperienceLevel
from app.domain.candidate.profile import (
    PROFILE_SCHEMA_VERSION,
    AwardEntry,
    CandidateProfile,
    EducationEntry,
    ExperienceEntry,
    Identity,
    LanguageEntry,
    ProjectEntry,
    PublicationEntry,
    ReferenceEntry,
    TechnicalSkills,
)
from app.domain.candidate.skills import Skill, SkillCategory
from app.domain.candidate.validation import validate_profile
from app.domain.common.errors import PermanentError
from app.domain.common.ids import CandidateId
from app.domain.common.text_norm import Seniority

pytestmark = pytest.mark.unit


def _valid_profile() -> CandidateProfile:
    return CandidateProfile(
        identity=Identity(
            name="Ada Lovelace",
            email="ada@example.com",
            phone="+1 555 0100",
            location="London, UK",
            linkedin_url="https://linkedin.com/in/ada",
            github_url="https://github.com/ada",
            status="employed",
            constraints=("remote-only",),
        ),
        languages=(LanguageEntry(language="English", level="C2"),),
        education=(
            EducationEntry(
                degree="BSc Mathematics",
                period="2010-2014",
                institution="Imperial College",
                key_topics=("algorithms",),
            ),
        ),
        experience=(
            ExperienceEntry(
                title="ML Engineer",
                company="Acme",
                period="2020-2024",
                location="London",
                achievements=("shipped a RAG pipeline",),
                project_phases=("design",),
            ),
        ),
        projects=(
            ProjectEntry(
                name="vector-db",
                description="embedded search",
                role="lead",
                period="2023",
                technologies=("python",),
                url="https://github.com/ada/vector-db",
            ),
        ),
        technical_skills=TechnicalSkills(
            programming_ml=("python",),
            domain_expertise=("nlp",),
            software_tools=("docker",),
        ),
        publications=(
            PublicationEntry(
                authors=("A. Lovelace",),
                year=2021,
                title="On embeddings",
                journal="J. ML",
                doi_url="https://doi.org/10.0000/xyz",
            ),
        ),
        awards=(AwardEntry(name="Best Paper", event="NeurIPS", year=2021),),
        references=(
            ReferenceEntry(
                name="Grace Hopper",
                title="Professor",
                company="Yale",
                email="grace@example.com",
                phone="+1 555 0101",
            ),
        ),
        behavioral_profile_id="bp-1",
        writing_style_id="ws-1",
    )


class TestIdentity:
    def test_defaults(self) -> None:
        identity = Identity()
        assert identity.name == ""
        assert identity.status == "employed"
        assert identity.constraints == ()

    def test_invalid_status_raises(self) -> None:
        with pytest.raises(PermanentError):
            Identity(status="retired")  # type: ignore[arg-type]

    def test_all_statuses_accepted(self) -> None:
        for status in (
            "employed",
            "unemployed",
            "student",
            "contract",
            "notice_period",
        ):
            assert Identity(status=status).status == status

    def test_frozen(self) -> None:
        identity = Identity(name="Ada")
        with pytest.raises(FrozenInstanceError):
            identity.name = "Grace"  # type: ignore[misc]

    def test_slots(self) -> None:
        assert not hasattr(Identity(), "__dict__")

    def test_round_trip(self) -> None:
        identity = Identity(
            name="Ada",
            email="ada@example.com",
            status="notice_period",
            constraints=("remote-only",),
        )
        assert Identity.from_dict(identity.to_dict()) == identity


class TestLanguageEntry:
    def test_defaults(self) -> None:
        entry = LanguageEntry()
        assert entry.language == ""
        assert entry.level == ""
        assert entry.notes == ""

    def test_round_trip(self) -> None:
        entry = LanguageEntry(language="German", level="B2", notes="working")
        assert LanguageEntry.from_dict(entry.to_dict()) == entry

    def test_frozen(self) -> None:
        with pytest.raises(FrozenInstanceError):
            entry = LanguageEntry(language="English")
            entry.level = "C2"  # type: ignore[misc]


class TestEducationEntry:
    def test_defaults(self) -> None:
        entry = EducationEntry()
        assert entry.key_topics == ()
        assert entry.in_progress is False
        assert entry.expected_completion is None

    def test_round_trip(self) -> None:
        entry = EducationEntry(
            degree="BSc",
            period="2010-2014",
            institution="Imperial",
            key_topics=("algorithms", "maths"),
            in_progress=True,
            expected_completion="2026-06",
        )
        assert EducationEntry.from_dict(entry.to_dict()) == entry

    def test_round_trip_without_expected_completion(self) -> None:
        entry = EducationEntry(degree="BSc", in_progress=False)
        assert EducationEntry.from_dict(entry.to_dict()) == entry


class TestExperienceEntry:
    def test_defaults(self) -> None:
        entry = ExperienceEntry()
        assert entry.achievements == ()
        assert entry.project_phases == ()

    def test_round_trip(self) -> None:
        entry = ExperienceEntry(
            title="ML Engineer",
            company="Acme",
            period="2020-2024",
            location="London",
            achievements=("shipped a RAG pipeline",),
            project_phases=("design", "delivery"),
        )
        assert ExperienceEntry.from_dict(entry.to_dict()) == entry


class TestProjectEntry:
    def test_defaults(self) -> None:
        entry = ProjectEntry()
        assert entry.technologies == ()
        assert entry.url == ""

    def test_round_trip(self) -> None:
        entry = ProjectEntry(
            name="vector-db",
            description="embedded search",
            role="lead",
            period="2023",
            technologies=("python", "redis"),
            url="https://github.com/ada/vector-db",
        )
        assert ProjectEntry.from_dict(entry.to_dict()) == entry


class TestTechnicalSkills:
    def test_defaults(self) -> None:
        skills = TechnicalSkills()
        assert skills.programming_ml == ()
        assert skills.domain_expertise == ()
        assert skills.software_tools == ()

    def test_round_trip(self) -> None:
        skills = TechnicalSkills(
            programming_ml=("python",),
            domain_expertise=("nlp",),
            software_tools=("docker",),
        )
        assert TechnicalSkills.from_dict(skills.to_dict()) == skills


class TestPublicationEntry:
    def test_defaults(self) -> None:
        entry = PublicationEntry()
        assert entry.authors == ()
        assert entry.year is None

    def test_round_trip(self) -> None:
        entry = PublicationEntry(
            authors=("A. Lovelace", "G. Hopper"),
            year=2021,
            title="On embeddings",
            journal="J. ML",
            doi_url="https://doi.org/10.0000/xyz",
        )
        assert PublicationEntry.from_dict(entry.to_dict()) == entry

    def test_round_trip_without_year(self) -> None:
        entry = PublicationEntry(title="Untitled")
        assert PublicationEntry.from_dict(entry.to_dict()) == entry


class TestAwardEntry:
    def test_defaults(self) -> None:
        entry = AwardEntry()
        assert entry.year is None

    def test_round_trip(self) -> None:
        entry = AwardEntry(name="Best Paper", event="NeurIPS", year=2021)
        assert AwardEntry.from_dict(entry.to_dict()) == entry


class TestReferenceEntry:
    def test_defaults(self) -> None:
        entry = ReferenceEntry()
        assert entry.name == ""
        assert entry.phone == ""

    def test_round_trip(self) -> None:
        entry = ReferenceEntry(
            name="Grace Hopper",
            title="Professor",
            company="Yale",
            email="grace@example.com",
            phone="+1 555 0101",
        )
        assert ReferenceEntry.from_dict(entry.to_dict()) == entry


class TestCandidateProfile:
    def test_defaults(self) -> None:
        profile = CandidateProfile()
        assert profile.version == PROFILE_SCHEMA_VERSION
        assert profile.updated_at is None
        assert profile.identity == Identity()
        assert profile.languages == ()
        assert profile.experience == ()
        assert profile.technical_skills == TechnicalSkills()
        assert profile.behavioral_profile_id is None
        assert profile.writing_style_id is None

    def test_round_trip(self) -> None:
        profile = _valid_profile()
        assert CandidateProfile.from_dict(profile.to_dict()) == profile

    def test_json_round_trip(self) -> None:
        profile = _valid_profile()
        payload = json.loads(json.dumps(profile.to_dict()))
        assert CandidateProfile.from_dict(payload) == profile

    def test_updated_at_survives_serialization(self) -> None:
        updated_at = datetime(2024, 6, 1, 12, 0, tzinfo=UTC)
        profile = CandidateProfile(updated_at=updated_at)
        restored = CandidateProfile.from_dict(profile.to_dict())
        assert restored.updated_at == updated_at

    def test_frozen(self) -> None:
        profile = CandidateProfile()
        with pytest.raises(FrozenInstanceError):
            profile.version = 2  # type: ignore[misc]

    def test_slots(self) -> None:
        assert not hasattr(CandidateProfile(), "__dict__")

    def test_from_dict_tolerates_missing_keys(self) -> None:
        profile = CandidateProfile.from_dict({})
        assert profile.version == PROFILE_SCHEMA_VERSION
        assert profile.identity.name == ""
        assert profile.experience == ()


class TestSkill:
    def test_fields(self) -> None:
        skill = Skill(
            name="python",
            category=SkillCategory.LANGUAGE,
            proficiency="expert",
            frameworks=("django", "fastapi"),
        )
        assert skill.name == "python"
        assert skill.category is SkillCategory.LANGUAGE
        assert skill.proficiency == "expert"
        assert skill.frameworks == ("django", "fastapi")

    def test_default_proficiency(self) -> None:
        skill = Skill(name="python", category=SkillCategory.LANGUAGE)
        assert skill.proficiency == "intermediate"
        assert skill.frameworks == ()

    def test_invalid_proficiency_raises(self) -> None:
        with pytest.raises(PermanentError):
            Skill(
                name="python",
                category=SkillCategory.LANGUAGE,
                proficiency="guru",  # type: ignore[arg-type]
            )

    def test_empty_name_raises(self) -> None:
        with pytest.raises(PermanentError):
            Skill(name="  ", category=SkillCategory.TOOL)

    def test_frozen(self) -> None:
        skill = Skill(name="python", category=SkillCategory.LANGUAGE)
        with pytest.raises(FrozenInstanceError):
            skill.name = "java"  # type: ignore[misc]


class TestExperienceLevel:
    def test_members_match_seniority(self) -> None:
        seniority_names = {s.name for s in Seniority}
        level_names = {e.name for e in ExperienceLevel}
        assert level_names == seniority_names

    def test_rank_ordering(self) -> None:
        assert ExperienceLevel.INTERN.rank < ExperienceLevel.EXECUTIVE.rank
        assert ExperienceLevel.UNKNOWN.rank == -1

    def test_from_seniority(self) -> None:
        assert ExperienceLevel.from_seniority(Seniority.SENIOR) is (
            ExperienceLevel.SENIOR
        )
        assert ExperienceLevel.from_seniority(Seniority.UNKNOWN) is (
            ExperienceLevel.UNKNOWN
        )


class TestMigrateCareerProfile:
    def test_maps_identity_fields(self) -> None:
        career_profile = CareerCandidateProfile(
            candidate_id=CandidateId("cand-1"),
            full_name="Ada Lovelace",
            email="ada@example.com",
            phone="+1 555 0100",
            location_city="London",
            location_country="UK",
            extracted_at=datetime(2024, 6, 1, tzinfo=UTC),
        )
        migrated = migrate_career_profile_to_candidate_profile(career_profile)
        assert migrated.identity.name == "Ada Lovelace"
        assert migrated.identity.email == "ada@example.com"
        assert migrated.identity.phone == "+1 555 0100"
        assert migrated.identity.location == "London, UK"
        assert migrated.updated_at == datetime(2024, 6, 1, tzinfo=UTC)

    def test_classifies_links(self) -> None:
        career_profile = CareerCandidateProfile(
            candidate_id=CandidateId("cand-1"),
            full_name="Ada",
            email="ada@example.com",
            links=(
                "https://linkedin.com/in/ada",
                "https://github.com/ada",
                "https://ada.dev",
            ),
        )
        migrated = migrate_career_profile_to_candidate_profile(career_profile)
        assert migrated.identity.linkedin_url == "https://linkedin.com/in/ada"
        assert migrated.identity.github_url == "https://github.com/ada"

    def test_unclassified_sections_stay_empty(self) -> None:
        career_profile = CareerCandidateProfile(
            candidate_id=CandidateId("cand-1"),
            full_name="Ada",
            email="ada@example.com",
        )
        migrated = migrate_career_profile_to_candidate_profile(career_profile)
        assert migrated.languages == ()
        assert migrated.education == ()
        assert migrated.experience == ()
        assert migrated.projects == ()
        assert migrated.version == PROFILE_SCHEMA_VERSION

    def test_explicit_updated_at_wins(self) -> None:
        career_profile = CareerCandidateProfile(
            candidate_id=CandidateId("cand-1"),
            full_name="Ada",
            email="ada@example.com",
            extracted_at=datetime(2024, 6, 1, tzinfo=UTC),
        )
        explicit = datetime(2025, 1, 1, tzinfo=UTC)
        migrated = migrate_career_profile_to_candidate_profile(
            career_profile,
            updated_at=explicit,
        )
        assert migrated.updated_at == explicit

    def test_migrated_profile_is_incomplete_without_experience(self) -> None:
        career_profile = CareerCandidateProfile(
            candidate_id=CandidateId("cand-1"),
            full_name="Ada",
            email="ada@example.com",
        )
        migrated = migrate_career_profile_to_candidate_profile(career_profile)
        result = validate_profile(migrated)
        assert result.is_valid is False
        assert any("experience" in error for error in result.errors)


class TestValidateProfile:
    def test_valid_profile(self) -> None:
        result = validate_profile(_valid_profile())
        assert result.is_valid is True
        assert result.errors == ()
        assert result.warnings == ()
        assert result.completeness == 1.0

    def test_missing_name(self) -> None:
        profile = _valid_profile()
        profile = CandidateProfile(
            version=profile.version,
            identity=Identity(email="ada@example.com"),
            experience=profile.experience,
        )
        result = validate_profile(profile)
        assert result.is_valid is False
        assert "identity.name is required" in result.errors

    def test_missing_email(self) -> None:
        profile = CandidateProfile(
            identity=Identity(name="Ada"),
            experience=(ExperienceEntry(title="Engineer"),),
        )
        result = validate_profile(profile)
        assert result.is_valid is False
        assert "identity.email is required" in result.errors

    def test_malformed_email(self) -> None:
        profile = CandidateProfile(
            identity=Identity(name="Ada", email="ada-at-example"),
            experience=(ExperienceEntry(title="Engineer"),),
        )
        result = validate_profile(profile)
        assert result.is_valid is False
        assert "identity.email must contain '@'" in result.errors

    def test_no_experience(self) -> None:
        profile = CandidateProfile(identity=Identity(name="Ada", email="a@b.c"))
        result = validate_profile(profile)
        assert result.is_valid is False
        assert "at least one experience entry is required" in result.errors

    def test_in_progress_education_without_completion_warns(self) -> None:
        profile = CandidateProfile(
            identity=Identity(name="Ada", email="a@b.c"),
            experience=(ExperienceEntry(title="Engineer"),),
            education=(EducationEntry(degree="BSc", in_progress=True),),
        )
        result = validate_profile(profile)
        assert result.is_valid is True
        assert len(result.warnings) == 1
        assert "expected_completion" in result.warnings[0]

    def test_completed_education_needs_no_completion_date(self) -> None:
        profile = CandidateProfile(
            identity=Identity(name="Ada", email="a@b.c"),
            experience=(ExperienceEntry(title="Engineer"),),
            education=(EducationEntry(degree="BSc", in_progress=False),),
        )
        result = validate_profile(profile)
        assert result.warnings == ()

    def test_unknown_language_level_warns(self) -> None:
        profile = CandidateProfile(
            identity=Identity(name="Ada", email="a@b.c"),
            experience=(ExperienceEntry(title="Engineer"),),
            languages=(LanguageEntry(language="Klingon", level="fluentish"),),
        )
        result = validate_profile(profile)
        assert result.is_valid is True
        assert any("languages[0]" in warning for warning in result.warnings)

    @pytest.mark.parametrize("level", ["A1", "B2", "C2", "native", "Fluent"])
    def test_known_language_levels_do_not_warn(self, level: str) -> None:
        profile = CandidateProfile(
            identity=Identity(name="Ada", email="a@b.c"),
            experience=(ExperienceEntry(title="Engineer"),),
            languages=(LanguageEntry(language="English", level=level),),
        )
        result = validate_profile(profile)
        assert result.warnings == ()

    def test_completeness_of_empty_profile(self) -> None:
        result = validate_profile(CandidateProfile())
        assert result.completeness == 0.0

    def test_completeness_of_minimal_profile(self) -> None:
        profile = CandidateProfile(
            identity=Identity(name="Ada", email="a@b.c"),
            experience=(ExperienceEntry(title="Engineer"),),
        )
        result = validate_profile(profile)
        # name 0.10 + email 0.10 + experience 0.15
        assert result.completeness == pytest.approx(0.35)

    def test_completeness_is_bounded(self) -> None:
        result = validate_profile(_valid_profile())
        assert 0.0 <= result.completeness <= 1.0

    def test_as_dict(self) -> None:
        result = validate_profile(CandidateProfile())
        payload = result.as_dict()
        assert payload["is_valid"] is False
        assert isinstance(payload["errors"], list)
        assert isinstance(payload["warnings"], list)
        assert isinstance(payload["completeness"], float)
