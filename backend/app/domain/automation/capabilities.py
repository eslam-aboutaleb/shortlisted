"""Implemented execution modes; an approval never creates a missing executor."""

from app.domain.automation.policy import AutoApplyMode
from app.domain.common.errors import PermanentError

POLICY_MODES = frozenset(
    {AutoApplyMode.DISCOVER_ONLY, AutoApplyMode.PREPARE_ONLY, AutoApplyMode.REVIEW_EACH}
)
BATCH_MODES = frozenset({AutoApplyMode.PREPARE_ONLY, AutoApplyMode.REVIEW_EACH})
UNAVAILABLE_REASON = "Automated employer submission is not supported. Review each application."


class UnsupportedAutomationMode(PermanentError):  # noqa: N818
    code = "AUTOMATION_MODE_UNAVAILABLE"


def require_policy_mode(mode: AutoApplyMode) -> None:
    if mode not in POLICY_MODES:
        raise UnsupportedAutomationMode(UNAVAILABLE_REASON)
