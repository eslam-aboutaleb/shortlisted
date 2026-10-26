"""Truthful application-list semantics shared by persistence and API readers."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any

ATTENTION_STATUSES = frozenset(
    {
        "NEEDS_USER_INPUT",
        "READY_FOR_REVIEW",
        "SUBMISSION_UNCERTAIN",
        "BLOCKED",
        "FAILED",
    }
)


def confirmation_time(evidence: Mapping[str, Any] | None) -> datetime | None:
    if not evidence or not evidence.get("text") or not evidence.get("url"):
        return None
    try:
        moment = datetime.fromisoformat(str(evidence["captured_at"]))
        return moment if moment.tzinfo is not None else None
    except (ValueError, KeyError):
        return None


def display_stage(status: str, submitted_at: datetime | None) -> str:
    return "SUBMISSION_UNCERTAIN" if status == "SUBMITTED" and submitted_at is None else status


def next_action(stage: str, mode: str = "REVIEW_AND_SUBMIT") -> str:
    if stage == "READY_FOR_REVIEW" and mode != "REVIEW_AND_SUBMIT":
        return "Review application"
    return {
        "NEEDS_USER_INPUT": "Answer question",
        "READY_FOR_REVIEW": "Review and submit",
        "SUBMITTED": "View confirmation",
        "SUBMISSION_UNCERTAIN": "Check submission",
        "FAILED": "Review failure",
        "BLOCKED": "Resolve blocker",
        "DISCOVERED": "Prepare application",
    }.get(stage, "View application")
