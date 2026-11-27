# Host requirements and measured completion (issue #49)

The server holds workflow state, eligibility, evidence checks, experience arithmetic and submission rules. The host model only calls tools with schema-valid arguments and fills in answers. Small tool-capable models work if they meet this list.

## Minimum host
- Structured tool calling that follows a JSON schema. A bad call returns `invalid_arguments`; nothing partial is saved.
- Context of at least 16k tokens. The autopilot chain's tool schemas measure about 2.6k tokens (largest tool: `submit_answers`, about 550). The CV and one job add the rest.
- Transport: stdio or streamable HTTP.
- No model key on the server. Search, screening, rating, answers and preparation are host-evaluated or deterministic.
- A browser, on the host side only, for filling the employer form. A CAPTCHA, login or security code is handed to the candidate, never solved.

## Diagnostic
`get_capabilities` returns `host_requirements`, `autopilot_chain` (the chain tools visible to the caller, in order) and `autopilot_missing` (chain tools the caller cannot see, for example a missing scope or provider). A host that sees a non-empty `autopilot_missing` knows which grant to ask for before starting.

## Measured, with no model
`tests/unit/application/test_host_requirements.py` fixes the budgets: at most 13 chain steps, 3.5k schema tokens for the chain, 800 for any one tool. A tool or description that grows past them fails the test.

## Not measured yet
Task-completion rates per model need a live host and real model calls. This repo has no such evals; the numbers above are size and step budgets only.
