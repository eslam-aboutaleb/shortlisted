"""The AI evaluation suite (spec §63, eng. spec §40-41).

Everything under `tests/evals/` is `@pytest.mark.eval` and is
excluded from the default fast gate
(`-m "not llm and not eval"`). The suite runs on `FakeLLMProvider`
with scripted responses and a frozen clock: no network, no real
model, no Docker.

Two deliverables live here:

* `datasets/*.json` - the regression fixtures, one file per
  behaviour. Every file is loaded by `support.load_dataset` and
  asserted on; `test_dataset_contract.py` fails when a file is
  empty, malformed, or read by no test.
* `test_adversarial.py` - the spec §63 truthfulness scenarios.
  Each one asserts the refusal *and* the grounded positive, so a
  mute system cannot pass them.

Synthetic candidates only (eng. spec §67). The names, employers,
institutions and contact details in this package are invented;
`test_dataset_contract.py` enforces that.
"""
