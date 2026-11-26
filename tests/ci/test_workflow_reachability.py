from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def workflow(name):
    return yaml.load(
        (ROOT / ".github/workflows" / name).read_text(), Loader=yaml.BaseLoader
    )


def validate_live_events(config):
    assert {"schedule", "workflow_dispatch"} <= config["on"].keys()
    condition = config["jobs"]["live-evals"]["if"]
    assert "schedule" in condition and "workflow_dispatch" in condition
    assert "pull_request" not in config["on"]


def test_nightly_conditions_have_event_triggers():
    validate_live_events(workflow("llm-evals.yml"))


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_removing_a_trigger_breaks_reachability(event):
    config = workflow("llm-evals.yml")
    del config["on"][event]
    with pytest.raises(AssertionError):
        validate_live_events(config)


def test_offline_evals_are_pr_required():
    config = workflow("ci.yml")
    assert "pull_request" in config["on"]
    job = config["jobs"]["offline-evals"]
    assert "if" not in job
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "run_offline_evals.py" in commands
    assert "--collect-only" not in commands
    assert "secrets." not in str(job)


def test_live_provider_not_run_on_pull_request():
    config = workflow("llm-evals.yml")
    assert "pull_request" not in config["on"]
    assert config["permissions"] == {"contents": "read"}
    assert "github.ref == 'refs/heads/main'" in config["jobs"]["live-evals"]["if"]


def test_ci_cannot_update_visual_baselines():
    config = workflow("ci.yml")
    assert "--update-snapshots" not in str(config)
    assert "git diff --exit-code -- frontend/e2e/baselines" in str(config)
