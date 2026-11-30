from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.application.capabilities.discovery import DiscoveryCommands
from app.domain.common.ids import CandidateId
from app.domain.job.user_decision import build_decision
from app.infrastructure.db.repositories.in_memory._base import MemorySession
from app.infrastructure.db.repositories.in_memory.user_decision import (
    InMemoryUserDecisionRepository,
)

pytestmark = pytest.mark.unit


class FakeUow:
    def __init__(self, applied: set[str]) -> None:
        confirmed = applied

        class Applications:
            async def has_confirmed_submission(self, *, candidate_id: Any, job_id: Any) -> bool:
                del candidate_id
                return str(job_id) in confirmed

        class Settings:
            async def get(self, candidate_id: Any) -> None:
                del candidate_id
                return None  # no saved choices: nothing is filtered by the tool

        class Profiles:
            async def get(self, candidate_id: Any) -> Any:
                del candidate_id
                return None  # no CV profile either: nothing is filtered

        class Resumes:
            async def get_original(self, *, candidate_id: Any) -> Any:
                del candidate_id
                return None  # no stored CV: nothing is filtered

        self.repositories = SimpleNamespace(
            applications=Applications(),
            settings=Settings(),
            candidate_profiles=Profiles(),
            resumes=Resumes(),
            user_decisions=InMemoryUserDecisionRepository(MemorySession()),
        )

    async def __aenter__(self) -> FakeUow:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class FakeContext:
    def __init__(self) -> None:
        self.record = SimpleNamespace(id="op1", arguments={"query": "python"})
        self.checkpoints: list[dict[str, Any]] = []

    async def check_cancelled(self) -> None:
        return None

    async def checkpoint(self, data: dict[str, Any]) -> None:
        self.checkpoints.append(data)


def item(
    job_id: str,
    *,
    hiring: str = "unknown",
    title: str = "Backend Engineer",
    requirement_matches: tuple[str, ...] = ("python",),
) -> dict[str, Any]:
    return {
        "id": job_id,
        "title": title,
        "verification": {"geographic_hiring": hiring},
        "ranking": {"title_matches": 1, "requirement_matches": list(requirement_matches)},
    }


def commands(applied: set[str]) -> DiscoveryCommands:
    return DiscoveryCommands(
        uow_factory=lambda: FakeUow(applied),  # type: ignore[arg-type, return-value]
        sources=(),
        fx=None,  # type: ignore[arg-type]
        events=None,  # type: ignore[arg-type]
    )


async def test_only_open_unapplied_title_matching_jobs_count_toward_the_target() -> None:
    context = FakeContext()
    jobs = [
        item("good1"),
        item("excluded", hiring="excluded"),
        item("applied"),
        item("offtitle", title="QA Engineer"),
        item("good2"),
    ]

    async def one_pass(args: dict[str, Any]) -> dict[str, Any]:
        return {"jobs": jobs, "sources_queried": 1, "errors": []}

    result, info = await commands({"applied"})._until_target(
        context, one_pass, (SimpleNamespace(name="ashby"),), CandidateId("owner"), 2
    )

    assert [j["id"] for j in result["jobs"]] == ["good1", "good2"]
    assert info["target_met"] and info["stopped_because"] == "target_met"
    assert context.checkpoints and context.checkpoints[-1]["qualifying_total"] == 2


async def test_a_related_title_counts_only_when_the_posting_names_the_technology() -> None:
    context = FakeContext()
    jobs = [
        item("plain", title="Software Engineer", requirement_matches=("python",)),
        item("plain-other", title="Software Engineer", requirement_matches=("java",)),
        item("sre", title="Site Reliability Engineer", requirement_matches=("python",)),
        item("designer", title="Product Designer", requirement_matches=("python",)),
    ]

    async def one_pass(args: dict[str, Any]) -> dict[str, Any]:
        return {"jobs": jobs, "sources_queried": 1, "errors": []}

    result, info = await commands(set())._until_target(
        context, one_pass, (SimpleNamespace(name="ashby"),), CandidateId("owner"), 4
    )

    assert [j["id"] for j in result["jobs"]] == ["plain"]
    assert not info["target_met"]


async def test_no_source_answering_reports_unavailable() -> None:
    async def one_pass(args: dict[str, Any]) -> dict[str, Any]:
        return {"jobs": [], "sources_queried": 0, "errors": []}

    result, info = await commands(set())._until_target(
        FakeContext(), one_pass, (SimpleNamespace(name="x"),), CandidateId("owner"), 1
    )

    assert result["status"] == "unavailable" and not info["target_met"]


async def test_skipped_companies_do_not_count_toward_the_target() -> None:
    jobs = [
        {**item("clera1"), "company": "Clera"},
        {**item("fine1"), "company": "Acme Labs"},
        {**item("clera2"), "company": "  CLERA  Inc"},
        {**item("fine2"), "company": "Supabase"},
    ]

    async def one_pass(args: dict[str, Any]) -> dict[str, Any]:
        return {"jobs": jobs, "sources_queried": 1, "errors": []}

    result, info = await commands(set())._until_target(
        FakeContext(),
        one_pass,
        (SimpleNamespace(name="ashby"),),
        CandidateId("owner"),
        2,
        skipped=("clera",),
    )

    assert [j["id"] for j in result["jobs"]] == ["fine1", "fine2"]
    assert info["target_met"]


async def test_the_skip_list_is_the_saved_exclusions_plus_this_searchs_own() -> None:
    class Settings:
        async def get(self, candidate_id: Any) -> Any:
            del candidate_id
            exclusions = SimpleNamespace(names=("Gramian",))
            return (SimpleNamespace(excluded_companies=exclusions), 1)

    class Uow(FakeUow):
        def __init__(self) -> None:
            super().__init__(set())
            self.repositories.settings = Settings()  # type: ignore[attr-defined]

    context = FakeContext()
    context.record.arguments = {"query": "x", "exclude_companies": ["Clera", "Welo"]}
    context.record.principal = "owner"
    cmds = DiscoveryCommands(
        uow_factory=lambda: Uow(),  # type: ignore[arg-type, return-value]
        sources=(),
        fx=None,  # type: ignore[arg-type]
        events=None,  # type: ignore[arg-type]
    )

    assert await cmds._skipped_companies(context) == ("Gramian", "Clera", "Welo")  # type: ignore[arg-type]


async def test_the_skip_list_includes_companies_the_user_excluded_by_decision() -> None:
    decisions = InMemoryUserDecisionRepository(MemorySession())
    await decisions.record("owner", build_decision("exclude_company", "Acme, Inc."))
    await decisions.record("owner", build_decision("skip", "job-1"))
    await decisions.record("someone-else", build_decision("exclude_company", "Beta"))

    class Uow(FakeUow):
        def __init__(self) -> None:
            super().__init__(set())
            self.repositories.settings = SimpleNamespace(get=_no_saved_settings)  # type: ignore[attr-defined]
            self.repositories.user_decisions = decisions

    context = FakeContext()
    context.record.arguments = {"query": "x", "exclude_companies": ["Clera"]}
    context.record.principal = "owner"
    cmds = DiscoveryCommands(
        uow_factory=lambda: Uow(),  # type: ignore[arg-type, return-value]
        sources=(),
        fx=None,  # type: ignore[arg-type]
        events=None,  # type: ignore[arg-type]
    )

    assert await cmds._skipped_companies(context) == ("Acme, Inc.", "Clera")  # type: ignore[arg-type]


async def _no_saved_settings(candidate_id: Any) -> None:
    del candidate_id


def test_company_matching_ignores_case_and_spacing() -> None:
    from app.application.capabilities.screening import excluded_company_name as match

    assert match("  Clera   Inc ", ["welo", "CLERA"]) == "CLERA"
    assert match("Acme", ["clera", ""]) is None
    assert match("", ["clera"]) is None


def _choices_for(saved: Any, arguments: dict[str, Any]) -> Any:
    class Settings:
        async def get(self, candidate_id: Any) -> Any:
            del candidate_id
            return (saved, 1) if saved is not None else None

    class Uow(FakeUow):
        def __init__(self) -> None:
            super().__init__(set())
            self.repositories.settings = Settings()  # type: ignore[attr-defined]

    context = FakeContext()
    context.record.arguments = arguments
    cmds = DiscoveryCommands(
        uow_factory=lambda: Uow(),  # type: ignore[arg-type, return-value]
        sources=(),
        fx=None,  # type: ignore[arg-type]
        events=None,  # type: ignore[arg-type]
    )
    return cmds._own_choices(context, CandidateId("owner"))  # type: ignore[arg-type]


async def test_saved_choices_drive_the_gates() -> None:
    saved = SimpleNamespace(
        eligibility_country="EG",
        workplace_types=(SimpleNamespace(value="REMOTE"),),
        included_roles=("ml engineer",),
        technologies=(),
    )

    country, remote_only, relevance = await _choices_for(saved, {})
    assert (country, remote_only) == ("EG", True)
    assert not relevance.empty() and "ml" in relevance.title_words


async def test_search_arguments_win_over_saved_choices() -> None:
    saved = SimpleNamespace(
        eligibility_country="EG",
        workplace_types=(SimpleNamespace(value="REMOTE"),),
        included_roles=(),
        technologies=(),
    )

    args = {"eligibility_country": "DE", "workplace_types": ["remote", "hybrid"]}
    assert (await _choices_for(saved, args))[:2] == ("DE", False)


async def test_no_saved_choice_and_no_query_means_nothing_is_required() -> None:
    assert (await _choices_for(None, {}))[:2] == (None, False)


async def test_discovery_mode_reads_the_roles_from_the_cv_profile() -> None:
    from app.domain.candidate.profile import (
        CandidateProfile,
        ExperienceEntry,
        TechnicalSkills,
    )

    profile = CandidateProfile(
        experience=(
            ExperienceEntry(title="Machine Learning Engineer"),
            ExperienceEntry(title="AI Engineer"),
        ),
        technical_skills=TechnicalSkills(programming_ml=("python", "pytorch")),
    )

    class Uow(FakeUow):
        def __init__(self) -> None:
            super().__init__(set())
            self.repositories.candidate_profiles = SimpleNamespace(get=_profile_returns(profile))  # type: ignore[attr-defined]

    context = FakeContext()
    context.record.arguments = {}  # no role typed: the CV decides
    jobs = [
        item("ml", title="ML Engineer"),
        item("fde", title="Forward Deployed Engineer"),
        item("exec", title="Account Executive"),
        item("qa", title="QA Engineer"),
    ]

    async def one_pass(args: dict[str, Any]) -> dict[str, Any]:
        return {"jobs": jobs, "sources_queried": 1, "errors": []}

    cmds = DiscoveryCommands(
        uow_factory=lambda: Uow(),  # type: ignore[arg-type, return-value]
        sources=(),
        fx=None,  # type: ignore[arg-type]
        events=None,  # type: ignore[arg-type]
    )
    result, info = await cmds._until_target(
        context, one_pass, (SimpleNamespace(name="ashby"),), CandidateId("owner"), 4
    )

    assert [j["id"] for j in result["jobs"]] == ["ml", "fde"]
    assert not info["target_met"]


def _profile_returns(profile: Any) -> Any:
    async def get(candidate_id: Any) -> Any:
        del candidate_id
        return profile

    return get


async def test_discovery_mode_reads_the_stored_cv_text_before_a_profile_exists() -> None:
    class Uow(FakeUow):
        def __init__(self) -> None:
            super().__init__(set())
            self.repositories.resumes = SimpleNamespace(  # type: ignore[attr-defined]
                get_original=_resume_returns(
                    SimpleNamespace(
                        text=(
                            "Senior AI Fullstack / GenAI Engineer\n"
                            "Machine Learning Engineer | Beta Jan 2023 - Feb 2025\n"
                            "Python, PyTorch, Docker\n"
                        )
                    )
                )
            )

    context = FakeContext()
    context.record.arguments = {}  # no role typed, no profile extracted yet
    jobs = [
        item("ml", title="ML Engineer"),
        item("genai", title="GenAI Engineer"),
        item("exec", title="Account Executive"),
    ]

    async def one_pass(args: dict[str, Any]) -> dict[str, Any]:
        return {"jobs": jobs, "sources_queried": 1, "errors": []}

    cmds = DiscoveryCommands(
        uow_factory=lambda: Uow(),  # type: ignore[arg-type, return-value]
        sources=(),
        fx=None,  # type: ignore[arg-type]
        events=None,  # type: ignore[arg-type]
    )
    result, info = await cmds._until_target(
        context, one_pass, (SimpleNamespace(name="ashby"),), CandidateId("owner"), 3
    )

    assert [j["id"] for j in result["jobs"]] == ["ml", "genai"]
    assert not info["target_met"]


def _resume_returns(document: Any) -> Any:
    async def get_original(*, candidate_id: Any) -> Any:
        del candidate_id
        return document

    return get_original


def test_a_placeholder_query_does_not_beat_the_cv_wording() -> None:
    from app.application.capabilities.discovery import _source_query
    from app.application.matching.role_relevance import QueryRelevance

    from_cv = QueryRelevance.build(roles=("ai engineer",), technologies=("python",))
    assert _source_query("jobs", from_cv) == "ai engineer python"
    assert _source_query("", from_cv) == "ai engineer python"
    assert _source_query("ml engineer", from_cv) == "ml engineer"
    assert _source_query("jobs", QueryRelevance.build()) == "jobs"


async def test_model_assisted_expansion_is_off_unless_the_search_asks_for_it() -> None:
    from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider

    llm = FakeLLMProvider()
    llm.when(purpose="role_expansion").returns({"titles": ["AI Engineer"]})
    jobs = [item("ai", title="AI Engineer", requirement_matches=())]

    async def one_pass(args: dict[str, Any]) -> dict[str, Any]:
        return {"jobs": jobs, "sources_queried": 1, "errors": []}

    def commands_with(arguments: dict[str, Any]) -> Any:
        context = FakeContext()
        context.record.arguments = arguments
        return (
            DiscoveryCommands(
                uow_factory=lambda: FakeUow(set()),  # type: ignore[arg-type, return-value]
                sources=(),
                fx=None,  # type: ignore[arg-type]
                events=None,  # type: ignore[arg-type]
                llm=llm,
            ),
            context,
        )

    off, off_context = commands_with({"roles": ["prompt engineer"]})
    await off._until_target(
        off_context, one_pass, (SimpleNamespace(name="ashby"),), CandidateId("owner"), 1
    )
    assert llm.call_count == 0

    on, on_context = commands_with({"roles": ["prompt engineer"], "expand_roles_with_model": True})
    result, info = await on._until_target(
        on_context, one_pass, (SimpleNamespace(name="ashby"),), CandidateId("owner"), 1
    )
    assert llm.call_count == 1
    assert [j["id"] for j in result["jobs"]] == ["ai"]
    assert info["target_met"]
