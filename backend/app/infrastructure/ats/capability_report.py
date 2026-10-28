"""Fixture measurements are evidence; they do not certify production portals."""

import json
from pathlib import Path
from typing import Any

PROVIDERS = ("greenhouse", "lever", "ashby", "workday")
SCENARIOS = frozenset(
    {
        "simple",
        "multi-step",
        "file-upload",
        "dynamic-fields",
        "missing-required",
        "login",
        "otp",
        "captcha",
        "ambiguous-submit",
        "success",
    }
)


def capability_report(path: Path | None = None) -> dict[str, Any]:
    report_path = path or Path(__file__).resolve().parents[4] / "var/ats-capabilities.json"
    try:
        observed = json.loads(report_path.read_text())
        cases = (
            observed.get("cases", []) if observed.get("scope") == "synthetic-fixtures-only" else []
        )
    except (OSError, ValueError, TypeError):
        cases = []
    providers = []
    for provider in PROVIDERS:
        passed = sorted(
            {
                case.get("scenario")
                for case in cases
                if case.get("provider") == provider
                and case.get("passed") is True
                and case.get("scenario") in SCENARIOS
            }
        )
        providers.append(
            {
                "provider": provider,
                "version": 1,
                "fixture_cases_passed": len(passed),
                "fixture_cases_total": len(SCENARIOS),
                "tested_scenarios": passed,
                "fixture_verified": len(passed) == len(SCENARIOS),
                "live_portal_verification": "NOT_MEASURED",
                "supports_unattended_submission": False,
                "limitations": [
                    "Employer-specific changes require reinspection",
                    "Login, OTP and CAPTCHA require candidate intervention",
                    "Fixture coverage does not establish a live-site success rate",
                ],
            }
        )
    return {"scope": "synthetic-fixtures-only", "version": 1, "providers": providers}
