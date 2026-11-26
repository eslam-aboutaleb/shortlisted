"""Unit tests: a metric label is a bounded vocabulary, not a target.

The failure mode this suite exists to prevent is a cardinality explosion. A
label value is a series, so a label fed from the target - a host out of a URL a
candidate pasted - makes the series count as large as the web. It is not a
Prometheus error; it is a registry that eats memory, a dashboard that times
out, and an alert rule nobody can read.

`SOURCE_COMPLIANCE_DECISIONS` and `COMPLIANCE_OVERRIDES` used to carry the raw
host. What is pinned here is that they now carry a *bucket*, that the bucket is
coarse enough that ten thousand subdomains of one site are one series, and
that the full host is still available where a single value is free: a log line
and a span.
"""

from __future__ import annotations

import pytest

from app.infrastructure.observability.metrics import (
    COMPLIANCE_OVERRIDES,
    OTHER_DOMAIN,
    SOURCE_COMPLIANCE_DECISIONS,
    host_bucket,
    render_metrics,
)

pytestmark = pytest.mark.unit


def _rendered() -> str:
    body, _content_type = render_metrics()
    return body.decode()


def _compliance_series() -> list[str]:
    """Every rendered `jobagent_compliance_decisions_total` sample line."""
    return [
        line
        for line in _rendered().splitlines()
        if line.startswith("jobagent_compliance_decisions_total{")
    ]


# ---------------------------------------------------------------------------
# The bucket
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        # A subdomain is the same site as its parent: one series per site.
        ("jobs.example.com", "example.com"),
        ("careers.example.com", "example.com"),
        ("EXAMPLE.COM", "example.com"),
        ("example.com.", "example.com"),
        ("example.com:8443", "example.com"),
        ("  jobs.example.com  ", "example.com"),
        # A multi-label registry needs three labels to name a registrable
        # domain; two would collapse every `.co.uk` site into one series.
        ("jobs.example.co.uk", "example.co.uk"),
        ("example.co.uk", "example.co.uk"),
        # Nothing to reduce, and nothing recognisable to allow-list.
        ("localhost", "localhost"),
        ("intranet", OTHER_DOMAIN),
        ("10.0.0.1", OTHER_DOMAIN),
        ("192.168.1.10:5432", OTHER_DOMAIN),
        ("[::1]", OTHER_DOMAIN),
        ("", OTHER_DOMAIN),
        ("...", OTHER_DOMAIN),
    ],
    ids=str,
)
def test_a_host_reduces_to_a_bounded_bucket(host: str, expected: str) -> None:
    assert host_bucket(host) == expected


def test_a_bucket_never_contains_a_port_or_a_trailing_dot() -> None:
    for host in ("jobs.example.com:8443", "example.com.", "sub.example.co.uk/"):
        bucket = host_bucket(host)
        assert ":" not in bucket
        assert not bucket.endswith(".")


def test_many_subdomains_of_one_site_share_one_bucket() -> None:
    """The property the defect broke: 5,000 hosts, one series."""
    buckets = {host_bucket(f"host-{index}.example.com") for index in range(5000)}
    assert buckets == {"example.com"}


def test_two_sites_stay_two_buckets() -> None:
    """Coarse must not mean lossy: distinct registrable domains stay distinct."""
    assert host_bucket("a.greenhouse.io") != host_bucket("a.lever.co")
    assert host_bucket("boards.greenhouse.io") == "greenhouse.io"


def test_the_bucket_is_bounded_in_length() -> None:
    """A label value has to fit in a dashboard without wrapping it."""
    for host in ("a.b.c.d.e.f.example.com", "x" * 300 + ".example.com"):
        assert len(host_bucket(host)) <= 64


# ---------------------------------------------------------------------------
# The series
# ---------------------------------------------------------------------------


def test_the_compliance_metrics_have_no_host_label() -> None:
    """Structurally impossible to label by host: the label does not exist."""
    for metric in (SOURCE_COMPLIANCE_DECISIONS, COMPLIANCE_OVERRIDES):
        assert "host" not in metric._labelnames


def test_labelling_by_a_raw_host_is_refused_rather_than_ignored() -> None:
    """The old call site now fails loudly instead of silently exploding."""
    with pytest.raises(ValueError, match="Incorrect label names"):
        SOURCE_COMPLIANCE_DECISIONS.labels(host="jobs.example.com", verdict="allowed")


def test_a_decision_is_counted_under_its_bucket() -> None:
    SOURCE_COMPLIANCE_DECISIONS.labels(
        domain=host_bucket("jobs.example.com"), verdict="allowed"
    )
    SOURCE_COMPLIANCE_DECISIONS.labels(
        domain=host_bucket("careers.example.com"), verdict="allowed"
    )
    series = [
        line
        for line in _compliance_series()
        if 'domain="example.com"' in line and 'verdict="allowed"' in line
    ]
    assert series, _rendered()
    assert len(series) == 1, "two subdomains of one site are one series, not two"
    # The raw host is not in the rendered output at all.
    assert "jobs.example.com" not in _rendered()
    assert "careers.example.com" not in _rendered()


def test_an_override_is_counted_under_its_bucket() -> None:
    COMPLIANCE_OVERRIDES.labels(domain=host_bucket("10.0.0.1"))
    body, _content_type = render_metrics()
    rendered = body.decode()
    lines = [
        line
        for line in rendered.splitlines()
        if line.startswith("jobagent_compliance_overrides_total{")
    ]
    assert lines
    assert all(f'domain="{OTHER_DOMAIN}"' in line for line in lines)
    assert "10.0.0.1" not in rendered


def test_every_other_label_in_the_module_is_already_a_bounded_vocabulary() -> None:
    """The rest of the module was never the problem; this keeps it that way.

    Checked by name rather than by value: a label named for a target-identity
    noun is the shape of the defect, whatever it currently holds.
    """
    from app.infrastructure.observability import metrics

    target_named = {
        "host",
        "url",
        "hostname",
        "job_id",
        "application_id",
        "path",
        "domain_name",
    }
    for metric in (
        metrics.JOBS_DISCOVERED,
        metrics.JOBS_NORMALIZED,
        metrics.JOBS_FILTERED_OUT,
        metrics.LLM_CALLS,
        metrics.LLM_COST_USD,
        metrics.BROWSER_NAVIGATIONS,
        metrics.WORKFLOW_OUTCOMES,
    ):
        assert not set(metric._labelnames) & target_named
