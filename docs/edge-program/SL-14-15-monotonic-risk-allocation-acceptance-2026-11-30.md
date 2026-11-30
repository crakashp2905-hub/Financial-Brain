# SL-14-15 monotonic risk allocation acceptance

## Acceptance

At constant expected net alpha, the risk allocator must not increase a candidate's allocated weight as its estimated volatility or CVaR loss increases.

## Evidence

`tests/test_forward_edge_risk_allocator.py::test_higher_estimated_risk_never_increases_size_at_fixed_expected_value` runs two deterministic risk sweeps over six increasing levels. One varies volatility with CVaR fixed; the other varies CVaR with volatility fixed. Candidate identity, expected net alpha, correlation matrix and allocation policy remain unchanged. The allocation is asserted non-increasing at every adjacent level.

Commands:

- `python -m pytest tests/test_forward_edge_risk_allocator.py -q`: 4 passed.
- `ruff check tests/test_forward_edge_risk_allocator.py`: passed.
- `git diff --check`: passed.

This verifies the stated allocator monotonicity property over the tested risk domain; it does not establish profitability or market calibration.
