"""The LinkedIn session handoff (spec §11, opt-in).

The LinkedIn source never stores credentials. Signing in is a manual
handoff: this endpoint opens a headed browser on the source's own
persistent profile, the operator signs in themselves, and the source
records only *that* a session exists and when it was established. An
expired session locks the source until a person signs in again here.

The headed window opens on the machine the API runs on, so this is a
local-deployment endpoint: it exists for the operator running the app
on their own computer, which is the deployment the opt-in is for.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.domain.common.errors import NeedsUserActionError
from app.infrastructure.composition import build_linkedin_browser, linkedin_credentials
from app.infrastructure.sources.linkedin import LinkedInSourceState
from app.interfaces.api.routers.deps import Depends_principal

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/sources/linkedin/session",
    tags=["linkedin"],
    dependencies=[Depends_principal],
)

#: How long the headed window waits for a person to finish signing in.
_HANDOFF_TIMEOUT_SECONDS = 600.0


def _state_path(request: Request) -> Path:
    return LinkedInSourceState.path_for(request.app.state.settings.sources.linkedin.profile_dir)


def _status_payload(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    opt_in = linkedin_credentials(settings) is not None
    payload: dict[str, Any] = {
        "opt_in": opt_in,
        "session_established_at": None,
        "locked": False,
        "lock_reason": None,
        "locked_until": None,
        "health": "ok",
        "state_error": None,
    }
    if not opt_in:
        return payload
    try:
        state = LinkedInSourceState.load(_state_path(request))
    except NeedsUserActionError as exc:
        payload["state_error"] = exc.message
        payload["health"] = "alert"
        return payload
    payload.update(
        session_established_at=state.session_established_at,
        locked=state.locked(datetime.now(UTC)),
        lock_reason=state.lock_reason,
        locked_until=state.locked_until,
        health=state.health,
    )
    return payload


@router.get("")
async def session_status(request: Request) -> dict[str, Any]:
    """What the source believes about its session: no scraping, just state."""
    return _status_payload(request)


@router.post("", status_code=202)
async def begin_session_handoff(request: Request) -> dict[str, Any]:
    """Open a headed browser on the LinkedIn profile for a manual sign-in.

    Returns immediately; the window stays open for up to ten minutes.
    When a signed-in session appears, the lock and cooldowns clear and
    the source may run again. Nobody's password passes through this app:
    it never sees the sign-in form's contents.
    """
    settings = request.app.state.settings
    if linkedin_credentials(settings) is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "the LinkedIn source is off; set APP_SOURCES__LINKEDIN__EMAIL "
                "and APP_SOURCES__LINKEDIN__PASSWORD after reading the "
                "account-risk note in the settings docs"
            ),
        )
    running = getattr(request.app.state, "linkedin_handoff", None)
    if running is not None and not running.done():
        raise HTTPException(status_code=409, detail="a sign-in window is already open")

    async def handoff() -> None:
        browser = build_linkedin_browser(settings, headless=False)
        try:
            await browser.open()
            await browser.goto_feed()
            signed_in = await browser.wait_for_sign_in(timeout_seconds=_HANDOFF_TIMEOUT_SECONDS)
            if not signed_in:
                logger.info("linkedin session handoff timed out without a sign-in")
                return
            path = LinkedInSourceState.path_for(settings.sources.linkedin.profile_dir)
            state = LinkedInSourceState.load(path)
            state.session_established_at = datetime.now(UTC).isoformat()
            state.lock_reason = None
            state.locked_until = None
            state.cooldown_step = 0
            state.health = "ok"
            state.save(path)
            logger.info("linkedin session established by manual sign-in")
        except Exception:
            logger.exception("linkedin session handoff failed")
        finally:
            await browser.close()

    request.app.state.linkedin_handoff = asyncio.create_task(handoff())
    return {
        "detail": (
            "A browser window opened on LinkedIn. Sign in there; the source "
            "unlocks itself when the session appears. The window closes after "
            "ten minutes."
        )
    }


@router.delete("")
async def end_session(request: Request) -> dict[str, Any]:
    """Forget the session: the source is unconfigured until the next sign-in."""
    state = LinkedInSourceState.load(_state_path(request))
    state.session_established_at = None
    state.save(_state_path(request))
    return {"detail": "the LinkedIn session was forgotten; the source is off"}


__all__ = ["router"]
