import pytest
from scripts.run_offline_evals import summarize

from tests.evals.support import load_dataset

pytestmark = [pytest.mark.eval, pytest.mark.eval_offline]


def test_report_fails_on_a_perturbed_result_and_never_uses_skips_as_passes():
    assert summarize('<testsuite><testcase classname="job_fit"/></testsuite>')["passed"]
    assert not summarize(
        '<testsuite><testcase classname="job_fit"><failure/></testcase></testsuite>'
    )["passed"]
    assert not summarize(
        '<testsuite><testcase classname="job_fit"><skipped/></testcase></testsuite>'
    )["passed"]
    assert not summarize("<testsuite/>")["passed"]
    example = load_dataset("job_fit_accuracy").examples[0]
    with pytest.raises(AssertionError):
        example.assert_outcome({"unjustified_fit": 100})
