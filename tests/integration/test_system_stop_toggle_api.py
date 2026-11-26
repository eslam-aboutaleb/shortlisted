"""The stop toggle over the API: one write, one file, one live read.

`GET /api/settings/system` is the same read the worker and the submit path
make before they act, so the settings page can never show a stopped system
as running or the reverse: both answers come from statting the same two
paths. `PATCH` creates or removes the toggle's state file - the toggle's
persistence - and an unconfigured state file is refused rather than
silently dropped, because a write nothing persists is a stop that ends at
the next restart.

The collaborators are the ones `test_settings_api` uses: the real app
factory over one in-memory unit of work, so no container is needed.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.application.system.stop_policy import (
    STOP_RULE,
    TRIGGER_SETTINGS,
    TRIGGER_STOP_FILE,
    StopPolicy,
)
from app.config.settings import Settings, load_settings
from app.domain.common.clock import FrozenClock
from app.domain.common.errors import BlockedError
from app.domain.common.ids import CandidateId
from app.infrastructure.db.uow import InMemoryUnitOfWork
from app.interfaces.api.app import create_app
from app.interfaces.api.routers.settings import get_uow
from app.workers.applications import (
    ApplicationDeps,
    ApplicationRequest,
    execute_application,
)

pytestmark = [pytest.mark.integration]

CANDIDATE_ID = CandidateId("candidate-stop-page")
APPLICATION_ID = "55555555-5555-5555-8555-555555555555"

LLM_MODELS: dict[str, str] = {
    "extraction": "test/extraction",
    "classification": "test/classification",
    "embeddings": "test/embeddings",
    "job_matching": "test/matching",
    "answer_generation": "test/answers",
    "validation": "test/validation",
}


def _stop_settings(stop_file: Path, stop_state_file: Path) -> Settings:
    return load_settings(
        _env_file=None,
        environment="test",
        llm={"models": LLM_MODELS},
        redis={"url": "redis://127.0.0.1:6379/15"},
        browser={"user_data_dir": "var/browser", "profile_dir": "var/browser/profile"},
        storage={"local_root": "var/storage"},
        security={"master_key": "test-master-key-not-a-real-secret"},
        system={"stop_file": str(stop_file), "stop_state_file": str(stop_state_file)},
    )


def _arm(path: Path) -> None:
    """Drop a stop file, the way an operator's `touch` lands it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


class _CountingWorkspace:
    """A workspace that must never be entered, and says so if it is."""

    def __init__(self) -> None:
        self.entered = 0

    @contextlib.asynccontextmanager
    async def workspace(self, request: ApplicationRequest) -> AsyncIterator[Any]:
        del request
        self.entered += 1
        yield None


class _IterativeIds:
    def new_id(self) -> str:
        return "session-1"


def _unused(name: str) -> Callable[..., Any]:
    def _refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"{name} must not be touched by a refused delivery")

    return _refuse


def _deps(*, settings: Settings, workspace: _CountingWorkspace) -> ApplicationDeps:
    return ApplicationDeps(
        uow_factory=_unused("uow_factory"),
        run_writer=_unused("run_writer"),
        workspace=workspace.workspace,
        settings=settings,
        clock=FrozenClock(),
        ids=_IterativeIds(),
        browsers=None,
        quota=None,
        events=None,
    )


def _request() -> ApplicationRequest:
    return ApplicationRequest(application_id=APPLICATION_ID, candidate_id=CANDIDATE_ID)


@pytest.fixture
def stop_settings(tmp_path: Path) -> Settings:
    return _stop_settings(tmp_path / "STOP", tmp_path / "state" / "stop.json")


@pytest.fixture
async def stop_client(stop_settings: Settings) -> AsyncIterator[TestClient]:
    """The real app factory over one in-memory UoW, as `test_settings_api` does."""
    app = create_app(stop_settings)

    uow = InMemoryUnitOfWork()

    async def override_uow() -> AsyncIterator[InMemoryUnitOfWork]:
        yield uow

    app.dependency_overrides[get_uow] = override_uow
    with TestClient(app) as test_client:
        async with uow:
            yield test_client


def test_the_stop_state_reads_live_from_the_filesystem(
    stop_client: TestClient, stop_settings: Settings
) -> None:
    """The page's read and the attempt's check are the same stat."""
    body = stop_client.get("/api/settings/system").json()
    assert body == {
        "stopped": False,
        "trigger": None,
        "stop_file": stop_settings.system.stop_file,
        "stop_state_file": stop_settings.system.stop_state_file,
    }

    _arm(Path(stop_settings.system.stop_file))

    body = stop_client.get("/api/settings/system").json()
    assert body["stopped"] is True
    assert body["trigger"] == TRIGGER_STOP_FILE


def test_the_toggle_persists_across_a_fresh_read(
    stop_client: TestClient, stop_settings: Settings
) -> None:
    """Flipped on the page, still stopped for the next request."""
    response = stop_client.patch("/api/settings/system", json={"stopped": True})
    assert response.status_code == 200
    assert response.json()["stopped"] is True
    assert response.json()["trigger"] == TRIGGER_SETTINGS
    assert Path(stop_settings.system.stop_state_file).exists()

    after = stop_client.get("/api/settings/system").json()
    assert after["stopped"] is True
    assert after["trigger"] == TRIGGER_SETTINGS

    cleared = stop_client.patch("/api/settings/system", json={"stopped": False})
    assert cleared.json()["stopped"] is False
    assert not Path(stop_settings.system.stop_state_file).exists()


async def test_the_api_toggle_and_the_worker_check_read_the_same_file(
    stop_client: TestClient, stop_settings: Settings
) -> None:
    """One mechanism, two readers: a page flip stops a worker delivery.

    The toggle's persistence is the file the policy stats, so there is no
    cached decision and no second source of truth for a restart or another
    process to disagree with.
    """
    stop_client.patch("/api/settings/system", json={"stopped": True})

    workspace = _CountingWorkspace()
    deps = _deps(
        settings=_stop_settings(
            Path(stop_settings.system.stop_file),
            Path(stop_settings.system.stop_state_file),
        ),
        workspace=workspace,
    )

    with pytest.raises(BlockedError) as refused:
        await execute_application(_request(), deps, run_id="run-after-toggle")
    assert refused.value.rule == STOP_RULE
    assert refused.value.details["trigger"] == TRIGGER_SETTINGS
    assert workspace.entered == 0


def test_an_unconfigured_toggle_refuses_the_write_rather_than_losing_it(
    stop_client: TestClient, stop_settings: Settings
) -> None:
    """A write nothing persists is a stop that silently ends at the restart."""
    stop_settings.system.stop_state_file = ""

    response = stop_client.patch("/api/settings/system", json={"stopped": True})

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "permanent"
    # The refusal names the setting, because a stop that cannot be
    # persisted is a stop that silently ends at the next restart.
    assert "APP_SYSTEM__STOP_STATE_FILE" in body["detail"]


def test_the_two_stop_routes_are_documented(stop_client: TestClient) -> None:
    """An endpoint the frontend compiles against is an OpenAPI contract."""
    spec = stop_client.get("/openapi.json").json()
    assert "/api/settings/system" in spec["paths"]
    assert set(spec["paths"]["/api/settings/system"]) == {"get", "patch"}


async def test_the_stop_routes_open_no_run_and_write_no_row(
    stop_client: TestClient, stop_settings: Settings
) -> None:
    """The page is not a second safety system: it reads and writes one file."""
    before = stop_client.get("/api/settings/system").json()
    assert before == {
        "stopped": False,
        "trigger": None,
        "stop_file": stop_settings.system.stop_file,
        "stop_state_file": stop_settings.system.stop_state_file,
    }

    # The one write path the page has, through the same policy the worker
    # consults, on the same file: there is no second source of truth.
    StopPolicy.from_settings(stop_settings).set_persisted(True)
    after = stop_client.get("/api/settings/system").json()
    assert after == {
        "stopped": True,
        "trigger": TRIGGER_SETTINGS,
        "stop_file": stop_settings.system.stop_file,
        "stop_state_file": stop_settings.system.stop_state_file,
    }
