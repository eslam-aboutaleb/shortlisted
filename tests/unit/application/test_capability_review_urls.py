"""Review handoffs use configured web origins and never leak embedded credentials."""

import pytest

from app.application.capabilities.reads import application_review_url


@pytest.mark.parametrize(
    "base",
    [
        "",
        "javascript:alert(1)",
        "https://user:pass@example.com",
        "https://example.com?token=secret",
        "https://example.com#fragment",
        "https://[invalid",
    ],
)
def test_invalid_review_origins_produce_no_link(base):
    assert application_review_url(base, "app-1") is None


def test_review_link_preserves_deployment_prefix_and_quotes_the_identifier():
    assert (
        application_review_url("https://career.example/work/", "id/other?token=x")
        == "https://career.example/work/applications/id%2Fother%3Ftoken%3Dx"
    )
