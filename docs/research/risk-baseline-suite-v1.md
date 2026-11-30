# Matched risk baseline suite v1

`learning.risk_baselines` produces three long-only baseline weight vectors from
one frozen as-of snapshot and cost-model identity:

- **Risk-budgeted cash/momentum:** positive momentum net of costs, weighted by
  inverse volatility, capped by the name/gross budget, and scaled to a target
  portfolio volatility; no positive net momentum means CASH.
- **Volatility-targeted:** inverse-volatility weights scaled to the configured
  portfolio volatility, subject to name and gross caps.
- **Robust mean-variance:** projected-gradient optimization of net expected
  return minus an uncertainty penalty and covariance risk penalty, with
  long-only name and gross caps.

All three output the same dataset and cost-model-bound snapshot hash, per-name
weights, residual cash, and forecast volatility. These are policy constructors,
not replay performance results. Covariance, return, cost, uncertainty, and
volatility inputs remain caller supplied and uncalibrated; no strategy is
promoted based on these weights.
