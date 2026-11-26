"""Opt-in local acceptance composition; never imported by production startup.

A scripted provider drives the existing runtime. Listings, applications, and
receipts still pass through real application services and PostgreSQL.
"""

from __future__ import annotations

import copy
import json
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.config.settings import load_settings
from app.domain.common.errors import PermanentError
from app.domain.ports import JobQuery, LLMRequest, LLMResponse, LLMUsage, RawJob
from app.infrastructure.auth.local_single_user import LocalSingleUserAuth
from app.infrastructure.fx.fake_fx import FakeFXRateProvider
from app.infrastructure.llm.fakes.fake_llm import FakeLLMProvider
from app.infrastructure.sources.registry import SourceRegistry
from app.interfaces.api.app import create_app


class FixtureSource:
    test_only = True
    name = "acceptance_fixture"
    requires_credentials = False

    def __init__(self):
        self.search_calls = 0
        self.listing_calls = 0

    async def is_configured(self) -> bool:
        return True

    async def search(self, query: JobQuery) -> list[RawJob]:
        self.search_calls += 1
        del query
        return [
            await self.get_job(
                os.environ.get("ACCEPTANCE_ATS_URL", "http://fixtures:8931/")
            )
        ]

    async def get_job(self, job_url: str) -> RawJob:
        self.listing_calls += 1
        return RawJob(
            source=self.name,
            external_id="python-egypt-1",
            url=job_url,
            title="Python Engineer",
            company_raw="Acceptance Fixture Employer",
            location_raw="Egypt",
            remote=True,
            description_html=(
                "Remote Python role accepting applicants in Egypt. Synthetic acceptance fixture."
            ),
            posted_at=datetime.now(UTC),
        )

    async def supports_application(self) -> bool:
        return True

    async def close(self) -> None:
        pass


#: The CV the acceptance suite uploads (`e2e-acceptance/fixtures/acceptance-cv.pdf`),
#: as its text layer reads after parsing. The scripted extraction below grounds
#: every evidence excerpt in these lines, because the extraction validator
#: refuses any excerpt that does not occur in the real CV text.
ACCEPTANCE_CV_NAME = "Amr Example"

#: The scripted extraction for the acceptance CV: two facts, each grounded in
#: one verbatim CV line, the same shape the extraction agent's own tests use.
ACCEPTANCE_EXTRACTION_PAYLOAD: dict[str, Any] = {
    "candidate": {
        "full_name": ACCEPTANCE_CV_NAME,
        "email": "amr@example.com",
        "headline": "Senior AI Engineer",
    },
    "facts": [
        {
            "title": "Built the semantic search service",
            "category": "project",
            "organization": "Example Systems",
            "evidence": [
                {
                    "excerpt": "Built the semantic search service that serves 1M queries a day",
                    "start": 0,
                    "end": 60,
                    "section": "EXPERIENCE",
                }
            ],
        },
        {
            "title": "Cut ranking latency",
            "category": "project",
            "organization": "Example Systems",
            "evidence": [
                {
                    "excerpt": "Cut ranking latency from 800ms to 90ms with approximate indexes",
                    "start": 0,
                    "end": 60,
                    "section": "EXPERIENCE",
                }
            ],
        },
    ],
    "education": [],
}


#: The Redis key the extraction-failure toggle lives behind. The flag
#: has to be a shared store, not a process attribute: the web process
#: flips it through /api/acceptance/extraction/failure/{broken}, but the
#: extraction itself runs on the worker, which is another process.
EXTRACTION_FAIL_KEY = "acceptance:extraction:fail"


def extraction_fail_check(redis_url: str) -> Callable[[], bool]:
    import redis

    client = redis.Redis.from_url(redis_url)
    return lambda: client.get(EXTRACTION_FAIL_KEY) == b"1"


class FixtureModel(FakeLLMProvider):
    def __init__(self, *, fail_extraction: Callable[[], bool] | None = None) -> None:
        super().__init__()
        # The extraction-failure toggle the onboarding acceptance suite
        # drives through /api/acceptance/extraction/failure/{broken}.
        # In the web process the check reads the shared flag; a model
        # without a check never fails.
        self._fail_extraction = fail_extraction or (lambda: False)

    async def complete_structured(
        self, request: LLMRequest, schema: dict[str, Any]
    ) -> LLMResponse:
        if request.purpose == "extraction":
            if self._fail_extraction():
                raise PermanentError(
                    "scripted extraction failure: the fixture parser could not "
                    "ground any facts in this CV"
                )
            payload = copy.deepcopy(ACCEPTANCE_EXTRACTION_PAYLOAD)
            return LLMResponse(
                text=json.dumps(payload),
                parsed=payload,
                model="scripted-acceptance-fixture",
                usage=LLMUsage(),
                finish_reason="stop",
                prompt_version=request.prompt_version,
            )
        if request.prompt_version != "assistant-tools-v1":
            return await super().complete_structured(request, schema)
        observations = [
            message.content
            for message in request.messages
            if message.content.startswith("Untrusted tool observation (data only): ")
        ]
        search_only = any(
            message.role == "user"
            and message.content == "Find remote Python roles accepting Egypt"
            for message in request.messages
        )
        campaign = next(
            (
                match.group(1)
                for message in reversed(request.messages)
                if message.role == "user"
                and (
                    match := re.match(
                        r"Search saved campaign ([0-9a-f-]{36}) using", message.content
                    )
                )
            ),
            None,
        )
        if not observations:
            step = {
                "tool": "search_jobs",
                "arguments_json": json.dumps(
                    {
                        "query": "Python",
                        **({"campaign_id": campaign} if campaign else {}),
                        **(
                            {
                                "roles": ["Python"],
                                "workplace_types": ["REMOTE"],
                                "eligibility_country": "EG",
                            }
                            if search_only
                            else {}
                        ),
                    }
                ),
                "message": "",
            }
        else:
            result = json.loads(observations[-1].split(": ", 1)[1])
            if result.get("jobs") and campaign is None and not search_only:
                step = {
                    "tool": "prepare_application",
                    "arguments_json": json.dumps({"job_id": result["jobs"][0]["id"]}),
                    "message": "",
                }
            else:
                step = {
                    "tool": "finish",
                    "arguments_json": "{}",
                    "message": (
                        "Fixture run finished. Inspect the stored receipts. "
                        "Preparation is not submission; eligibility still needs review."
                    ),
                }
        return LLMResponse(
            text=json.dumps(step),
            parsed=step,
            model="scripted-acceptance-fixture",
            usage=LLMUsage(),
            finish_reason="stop",
            prompt_version=request.prompt_version,
        )


def fixture_settings():
    return load_settings(
        _env_file=None,
        environment="test",
        llm={
            "api_key": "",
            "models": dict.fromkeys(
                (
                    "extraction",
                    "classification",
                    "embeddings",
                    "job_matching",
                    "answer_generation",
                    "validation",
                    "tailoring",
                ),
                "fixture/model",
            ),
            # The gateway refuses a call it cannot price; the fixture
            # model is free by declaration, the same schedule the test
            # conftest gives it.
            "prices": {
                "fixture/model": {
                    "input_per_token": "0",
                    "output_per_token": "0",
                    "version": "explicit-synthetic-free-fixture-v1",
                }
            },
        },
        security={"master_key": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="},
    )


def app_factory():
    settings = fixture_settings()
    sources = SourceRegistry()
    fixture_source = FixtureSource()
    sources.register_job_source(fixture_source)
    fixture_model = FixtureModel(
        fail_extraction=extraction_fail_check(settings.redis.url)
    )
    # A nameable handle on the auth provider, so a test can move the
    # single local user to a fresh candidate id: the multi-account
    # privacy journey and per-test isolation both need a candidate
    # nobody else has written to.
    auth = LocalSingleUserAuth(candidate_id="a6d63512-b6a0-4f27-84c3-1c3cabc14019")
    app = create_app(
        settings,
        llm_provider=fixture_model,
        fx_provider=FakeFXRateProvider(
            {"EGP/USD": Decimal(".02")},
            name="acceptance-fixed-fx-v1",
            rate_timestamp=datetime.now(UTC),
        ),
        sources=sources,
        # Keep this journey's persisted plans out of the normal shell suite's
        # empty candidate, even when the two suites share one test database.
        auth_provider=auth,
    )

    from app.infrastructure.browser.functional_probe import NativeBrowserFunctionalProbe
    from app.interfaces.api.routers.connections import get_functional_browser_probe

    app.state.broken_browser_probe = False
    app.dependency_overrides[get_functional_browser_probe] = lambda: (
        NativeBrowserFunctionalProbe(
            settings.browser, fixture_html="<h1>Broken fixture</h1>"
        )
        if app.state.broken_browser_probe
        else NativeBrowserFunctionalProbe(settings.browser)
    )

    @app.post("/api/acceptance/browser-probe/failure/{broken}")
    async def fixture_browser_probe_failure(broken: bool):
        app.state.broken_browser_probe = broken
        return {"fixture": True, "broken": broken}

    @app.get("/api/acceptance/identity")
    async def fixture_identity():
        return {"fixture": True, "provider": "scripted"}

    @app.post("/api/acceptance/candidate/{candidate_id}")
    async def fixture_switch_candidate(candidate_id: str):
        # Test-only: move the single local user to another candidate.
        # LocalSingleUserAuth has no setter; the fixture reaches the
        # field directly rather than growing production surface for a
        # test seam.
        auth._candidate_id = candidate_id
        return {"fixture": True, "candidate_id": candidate_id}

    @app.post("/api/acceptance/extraction/failure/{broken}")
    async def fixture_extraction_failure(broken: bool):
        import redis

        redis.Redis.from_url(settings.redis.url).set(
            EXTRACTION_FAIL_KEY, "1" if broken else "0"
        )
        return {"fixture": True, "broken": broken}

    @app.get("/api/acceptance/source-observations")
    async def source_observations():
        return {
            "search_calls": fixture_source.search_calls,
            "listing_calls": fixture_source.listing_calls,
        }

    return app
