# Agent research rejection gates v1

`financial_brain.agents.rejections.evaluate_research_gate` applies six deterministic, fail-closed checks to a typed candidate snapshot and returns every applicable stable reason code:

- `INSUFFICIENT_SAMPLE`
- `LEAKAGE_DETECTED`
- `STALE_DATA`
- `MISSING_RIGHTS`
- `EXCESSIVE_COST`
- `UNSAFE_ACTION`

The result binds to a SHA-256 evidence reference. Inputs require finite sample/edge/cost values, explicit freshness and safety booleans, and an explicit rights state (unknown is rejected). Cost rejection occurs when expected gross edge does not exceed expected cost.

## Integration limitation

The shared evaluator is implemented and tested, but the campaign runner, strategy validators, and policy evaluator do not yet consume it as their single rejection source. Existing modules retain their own gate reasons; SL-03-06 remains PARTIAL until those paths are wired to this common contract and parity-tested.
