# Fat-tail correlated risk sizing v1

`learning.fat_tail_risk_sizing` evaluates a fixed allocation grid across joint
scenarios. Each scenario contains the same asset vector of returns and
per-asset costs plus an existing-book drawdown. Candidate loss includes
weighted correlated asset return, scenario-specific execution costs, quadratic
size-dependent market impact, and the existing-book drawdown. The selected
size is the largest grid point whose empirical upper-tail mean loss (CVaR) is
within the configured risk budget. If even size zero fails, the result visibly
reports zero size and the remaining book's CVaR.

This is a deterministic stress-sizing diagnostic. It does not source scenario
joint distributions, estimate realistic Indian impact/cost tails, account for
discrete lots or liquidity capacity, or connect to the portfolio allocator.
The grid step and risk budget can affect the result and require independent
calibration.
