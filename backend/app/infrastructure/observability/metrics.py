"""Prometheus metrics.

All counters and histograms are registered up front, in Phase 1, so a dashboard
or alert can be written before the pipeline that increments them exists. A
metric that appears only when its feature lands cannot be alerted on for the
time it is most needed: the early run.

Names follow the discovery funnel so the numbers compose:
`discovered -> normalized -> filtered -> scored -> shortlisted -> applied`.

**Every label is a bounded vocabulary.** A label is a series, so a label whose
value comes from the target - a host, a URL, a job id - multiplies the series
count by whatever the agent is pointed at. `host_bucket` is the one place a
host is reduced to something countable; the host itself belongs in a log line
or a span, where it costs one value instead of one series.
"""

from __future__ import annotations

import re
from typing import Final

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from prometheus_client.openmetrics.exposition import CONTENT_TYPE_LATEST as _OM_CONTENT_TYPE

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
OPENMETRICS_CONTENT_TYPE = _OM_CONTENT_TYPE

REGISTRY = CollectorRegistry(auto_describe=True)


def _counter(name: str, documentation: str, labels: tuple[str, ...]) -> Counter:
    return Counter(name, documentation, labels, registry=REGISTRY)


def _histogram(
    name: str, documentation: str, labels: tuple[str, ...], buckets: tuple[float, ...]
) -> Histogram:
    return Histogram(name, documentation, labels, buckets=buckets, registry=REGISTRY)


# --- discovery funnel --------------------------------------------------------

JOBS_DISCOVERED = _counter(
    "jobagent_jobs_discovered_total",
    "Jobs returned by any source, before normalisation.",
    ("source",),
)
JOBS_NORMALIZED = _counter(
    "jobagent_jobs_normalized_total", "Jobs successfully normalised.", ("source",)
)
JOBS_DEDUPLICATED = _counter(
    "jobagent_jobs_deduplicated_total",
    "Jobs dropped because their fingerprint already existed.",
    ("source",),
)
JOBS_FILTERED_OUT = _counter(
    "jobagent_jobs_filtered_out_total",
    "Jobs removed by a hard filter.",
    ("source", "reason"),
)
JOBS_SCORED = _counter("jobagent_jobs_scored_total", "Jobs that reached fit scoring.", ())
JOBS_SHORTLISTED = _counter(
    "jobagent_jobs_shortlisted_total", "Jobs the candidate shortlisted.", ()
)
JOBS_STALE_SALARY = _counter(
    "jobagent_jobs_salary_stale_total",
    "Jobs whose salary could not be resolved to a fresh rate.",
    ("currency",),
)

# --- applications ------------------------------------------------------------

APPLICATIONS_CREATED = _counter(
    "jobagent_applications_created_total", "Applications created.", ("source",)
)
APPLICATIONS_TRANSITIONS = _counter(
    "jobagent_applications_transitions_total",
    "Application status transitions, labelled by target status.",
    ("to_status",),
)
APPLICATIONS_SUBMITTED = _counter(
    "jobagent_applications_submitted_total",
    "Applications whose submission was confirmed.",
    ("ats",),
)
APPLICATIONS_UNCERTAIN = _counter(
    "jobagent_applications_submission_uncertain_total",
    "Submissions that could not be confirmed.",
    ("ats", "reason"),
)
APPLICATIONS_DOUBLESUBMIT_BLOCKED = _counter(
    "jobagent_applications_double_submit_blocked_total",
    "Compare-and-set submissions that matched zero rows.",
    ("ats",),
)
SYSTEM_STOPS = _counter(
    "jobagent_system_stops_total",
    "Application attempts refused because the system was stopped, by trigger.",
    ("trigger",),
)

# --- LLM ---------------------------------------------------------------------

LLM_CALLS = _counter(
    "jobagent_llm_calls_total", "LLM calls by purpose and outcome.", ("purpose", "outcome")
)
LLM_LATENCY = _histogram(
    "jobagent_llm_latency_seconds",
    "LLM call latency.",
    ("purpose",),
    (0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 40, 80),
)
LLM_TOKENS = _counter("jobagent_llm_tokens_total", "Tokens consumed.", ("purpose", "direction"))
LLM_COST_USD = _counter(
    "jobagent_llm_cost_usd_total", "Cumulative spend in USD.", ("purpose", "model")
)
LLM_SCHEMA_INVALID = _counter(
    "jobagent_llm_schema_invalid_total",
    "Responses that failed schema validation.",
    ("purpose",),
)
ANSWER_REVISIONS = _counter(
    "jobagent_answer_revisions_total",
    "Answer revisions by outcome.",
    ("outcome",),
)
ANSWER_REGENERATIONS = _counter(
    "jobagent_answer_regenerations_total",
    "Answers regenerated because validation failed.",
    ("reason",),
)

# --- browser -----------------------------------------------------------------

BROWSER_SESSIONS = _counter(
    "jobagent_browser_sessions_total", "Browser sessions started.", ("ats", "headless")
)
BROWSER_FAILURES = _counter(
    "jobagent_browser_failures_total",
    "Browser operation failures.",
    ("operation", "error"),
)
BROWSER_NAVIGATIONS = _counter(
    "jobagent_browser_navigations_total", "Navigations, by outcome.", ("outcome",)
)
BROWSER_EGRESS_BLOCKED = _counter(
    "jobagent_browser_egress_blocked_total",
    "Requests refused by the egress guard.",
    ("reason",),
)
USER_INTERVENTIONS = _counter(
    "jobagent_user_interventions_total",
    "Times a run paused for the candidate.",
    ("reason",),
)

# --- workflow ----------------------------------------------------------------

WORKFLOW_STARTS = _counter("jobagent_workflow_starts_total", "Workflow runs started.", ("kind",))
WORKFLOW_OUTCOMES = _counter(
    "jobagent_workflow_outcomes_total", "Workflow run outcomes.", ("kind", "status")
)
WORKFLOW_RETRIES = _counter("jobagent_workflow_retries_total", "Workflow retries.", ("kind",))
TASK_CRASHES = _counter(
    "jobagent_task_crashes_total",
    "Celery tasks that crashed and were redelivered.",
    ("task",),
)

# --- compliance and sources --------------------------------------------------

#: The label used for a host that is not a site: an IP literal, an unnamed
#: target, a host nobody has an allow-list entry for. One value, so it cannot
#: grow the series count.
OTHER_DOMAIN: Final[str] = "other"

#: Two-label suffixes that are not a registrable domain on their own. Without
#: this set, `jobs.example.co.uk` would bucket as `co.uk` and every second-level
#: registry in the world would share one series.
MULTI_LABEL_SUFFIXES: Final[frozenset[str]] = frozenset(
    {
        "co.uk",
        "org.uk",
        "ac.uk",
        "gov.uk",
        "com.au",
        "net.au",
        "org.au",
        "co.nz",
        "co.za",
        "com.br",
        "com.mx",
        "com.tr",
        "com.eg",
        "com.sa",
        "com.ae",
        "co.il",
        "co.in",
        "co.jp",
        "or.jp",
        "ne.jp",
        "com.cn",
        "com.ar",
        "com.sg",
    }
)

#: Single-label hosts that are recognised as themselves. An allow-list rather
#: than a rule, because anything unrecognised is safer as one shared `other`
#: series than as a series per name.
ALLOWED_HOSTS: Final[frozenset[str]] = frozenset({"localhost"})

#: Postings by the work-authorization sponsorship tier their text states and
#: the policy that read it. Both vocabularies are fixed and small - the tier is
#: one of offer/refusal/silence and the policy one of ignore/require/prefer -
#: so the series count is bounded by their product.
SPONSORSHIP_SIGNALS = _counter(
    "jobagent_sponsorship_signals_total",
    "Postings by work-authorization sponsorship tier and the policy that read it.",
    ("tier", "policy"),
)

#: A dotted-quad IPv4 literal. One host is not one site, and `1.1` is not a
#: domain, so an address gets the shared bucket instead.
_IPV4 = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")

#: A note for whoever owns the dashboards: these two counters carried a raw
#: `host` label and now carry `domain`, so their series identity changed. Not a
#: breaking change for Prometheus - a new label name is a new series, and a
#: query selecting `host=` returns nothing rather than erroring - but a panel
#: grouped by host has to be rewritten to `domain`.
SOURCE_COMPLIANCE_DECISIONS = _counter(
    "jobagent_compliance_decisions_total",
    "Compliance verdicts per registrable domain - a bounded bucket, not a host.",
    ("domain", "verdict"),
)
COMPLIANCE_OVERRIDES = _counter(
    "jobagent_compliance_overrides_total",
    "User-owned compliance overrides recorded, per registrable domain.",
    ("domain",),
)


# --- auth --------------------------------------------------------------------

#: Two values, fixed: a failed sign-in and a refused registration are the only
#: outcomes the accounts provider counts. An email or a token must never
#: become a label - that is how a metric turns into a credential dump.
AUTH_LOGIN_FAILURES = _counter(
    "jobagent_auth_login_failures_total",
    "Refused authentication attempts, by bounded reason.",
    ("reason",),
)


def host_bucket(host: str) -> str:
    """The registrable domain of `host`, as a bounded metric label.

    A host is target-influenced: this agent fetches URLs a candidate pasted, so
    the set of hosts is as large as the web. A label carrying one is an
    unbounded series count, which is how a registry's memory dies and a
    dashboard's query times out. The registrable domain is the coarsest label
    that still answers "which site is refusing us", and the full host stays in
    the log line and the span, where it is one value rather than one series.

    This is an approximation of the public suffix list, not the list itself:
    `example.co.uk` keeps three labels through `MULTI_LABEL_SUFFIXES`, and an
    unknown long suffix buckets one label coarser than the truth. Coarser is
    the safe direction - it can only merge series, never multiply them.
    """
    candidate = _bare_host(host)
    labels = candidate.split(".")
    if not candidate or not all(labels):
        return OTHER_DOMAIN
    if len(labels) < 2:
        return candidate if candidate in ALLOWED_HOSTS else OTHER_DOMAIN
    if _IPV4.fullmatch(candidate):
        return OTHER_DOMAIN
    if len(labels) > 2 and ".".join(labels[-2:]) in MULTI_LABEL_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _bare_host(host: str) -> str:
    """`host` lower-cased, without a port, a trailing dot or IPv6 brackets."""
    candidate = host.strip().lower().rstrip(".")
    if candidate.startswith("["):  # a bracketed IPv6 literal, with or without a port
        return candidate[1:].split("]", 1)[0]
    return candidate.rsplit(":", 1)[0] if candidate.count(":") == 1 else candidate


# --- gauges ------------------------------------------------------------------

ACTIVE_APPLICATIONS = Gauge(
    "jobagent_active_applications",
    "Applications not in a terminal state.",
    registry=REGISTRY,
)
WORKFLOWS_PAUSED = Gauge(
    "jobagent_workflows_paused", "Workflow runs waiting on the candidate.", registry=REGISTRY
)
LLM_BUDGET_REMAINING_USD = Gauge(
    "jobagent_llm_budget_remaining_usd",
    "Remaining budget for the current run.",
    ("scope",),
    registry=REGISTRY,
)


def render_metrics() -> tuple[bytes, str]:
    """Render the registry for a Prometheus scrape."""
    return generate_latest(REGISTRY), CONTENT_TYPE


__all__ = [
    "ACTIVE_APPLICATIONS",
    "ALLOWED_HOSTS",
    "ANSWER_REGENERATIONS",
    "ANSWER_REVISIONS",
    "APPLICATIONS_CREATED",
    "APPLICATIONS_DOUBLESUBMIT_BLOCKED",
    "APPLICATIONS_SUBMITTED",
    "APPLICATIONS_TRANSITIONS",
    "APPLICATIONS_UNCERTAIN",
    "AUTH_LOGIN_FAILURES",
    "BROWSER_EGRESS_BLOCKED",
    "BROWSER_FAILURES",
    "BROWSER_NAVIGATIONS",
    "BROWSER_SESSIONS",
    "COMPLIANCE_OVERRIDES",
    "CONTENT_TYPE",
    "JOBS_DEDUPLICATED",
    "JOBS_DISCOVERED",
    "JOBS_FILTERED_OUT",
    "JOBS_NORMALIZED",
    "JOBS_SCORED",
    "JOBS_SHORTLISTED",
    "JOBS_STALE_SALARY",
    "LLM_CALLS",
    "LLM_COST_USD",
    "LLM_LATENCY",
    "LLM_SCHEMA_INVALID",
    "LLM_TOKENS",
    "MULTI_LABEL_SUFFIXES",
    "OTHER_DOMAIN",
    "REGISTRY",
    "SOURCE_COMPLIANCE_DECISIONS",
    "SPONSORSHIP_SIGNALS",
    "SYSTEM_STOPS",
    "TASK_CRASHES",
    "USER_INTERVENTIONS",
    "WORKFLOWS_PAUSED",
    "WORKFLOW_OUTCOMES",
    "WORKFLOW_RETRIES",
    "WORKFLOW_STARTS",
    "host_bucket",
    "render_metrics",
]
