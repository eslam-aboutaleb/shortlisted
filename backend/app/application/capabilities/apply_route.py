"""What a host agent should expect when it applies through a given employer form.

A cheap agent should know before it fills a form where a human has to step
in. A CAPTCHA is never solved or worked around here: the host fills what it
can, stops before the submit click and hands the prefilled application to
the candidate. This reads only the URL, runs no browser and no model.
"""

from __future__ import annotations

from typing import Any, Final
from urllib.parse import urlsplit

#: provider -> (host suffixes, known barrier on submit, what is verified)
_PROVIDERS: Final[dict[str, tuple[tuple[str, ...], str, str]]] = {
    "ashby": (
        ("ashbyhq.com",),
        "Submit can raise an interactive reCAPTCHA (seen on a live Ashby posting). The form "
        "itself fills normally.",
        "Observed on a live posting; the challenge does not appear on every submit.",
    ),
    "greenhouse": (
        ("greenhouse.io",),
        "Some boards add reCAPTCHA or an email security code on submit.",
        "Observed by a browser run: react-select dropdowns need the menu opened and the option "
        "clicked (typing alone does not set them); option lists can be virtualized, so scroll or "
        "type to filter; a stale hidden phone-country listbox can match DOM queries, so filter "
        "to visible elements only.",
    ),
    "lever": (
        ("lever.co",),
        "Lever applications commonly carry an hCaptcha on submit.",
        "Not measured on live boards.",
    ),
    "workable": (
        ("workable.com",),
        "Workable forms can carry a reCAPTCHA on submit; the form questions are public.",
        "Form fill verified on a live posting; submit was not exercised.",
    ),
    "workday": (
        ("myworkdayjobs.com", "workday.com"),
        "Workday needs an employer account (login, email verification) before the form.",
        "Not measured on live portals.",
    ),
}

HANDOFF: Final[tuple[str, ...]] = (
    "Fill every field you can from ready_for_form, attach the CV, then stop before submit.",
    "If a CAPTCHA, a security-code email or a login appears at any point, stop. Never solve, "
    "bypass or retry it, and never use another account or a different network to get past it.",
    "Report to the candidate: the apply URL, that the form is prefilled and what is left "
    "(usually only the challenge and the submit click), and the answers you used.",
    "Mark the application as waiting on the candidate, not as failed or submitted.",
)


def apply_route(url: str) -> dict[str, Any]:
    """Provider, expected human steps and the handoff rule for an apply URL."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    for provider, (suffixes, barrier, verified) in _PROVIDERS.items():
        if any(host == s or host.endswith("." + s) for s in suffixes):
            return {
                "url": url,
                "provider": provider,
                "expected_barrier": barrier,
                "evidence": verified,
                "unattended_submit": False,
                "human_handoff": list(HANDOFF),
            }
    return {
        "url": url,
        "provider": "unknown",
        "expected_barrier": "Unknown employer form: a CAPTCHA, login or code may appear.",
        "evidence": "No data for this host.",
        "unattended_submit": False,
        "human_handoff": list(HANDOFF),
    }


__all__ = ["HANDOFF", "apply_route"]
