"""Prometheus metrics.

All counters and histograms are registered up front, in Phase 1, so a dashboard
or alert can be written before the pipeline that increments them exists. A
metric that appears only when its feature lands cannot be alerted on for the
time it is most needed: the early run.

Names follow the discovery funnel so the numbers compose:
`discovered -> normalized -> filtered -> scored -> shortlisted -> applied`.
"""

from __future__ import annotations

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

SOURCE_COMPLIANCE_DECISIONS = _counter(
    "jobagent_compliance_decisions_total",
    "Compliance verdicts per host.",
    ("host", "verdict"),
)
COMPLIANCE_OVERRIDES = _counter(
    "jobagent_compliance_overrides_total",
    "User-owned compliance overrides recorded.",
    ("host",),
)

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
    "ANSWER_REGENERATIONS",
    "APPLICATIONS_CREATED",
    "APPLICATIONS_DOUBLESUBMIT_BLOCKED",
    "APPLICATIONS_SUBMITTED",
    "APPLICATIONS_TRANSITIONS",
    "APPLICATIONS_UNCERTAIN",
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
    "REGISTRY",
    "SOURCE_COMPLIANCE_DECISIONS",
    "TASK_CRASHES",
    "USER_INTERVENTIONS",
    "WORKFLOWS_PAUSED",
    "WORKFLOW_OUTCOMES",
    "WORKFLOW_RETRIES",
    "WORKFLOW_STARTS",
    "render_metrics",
]
