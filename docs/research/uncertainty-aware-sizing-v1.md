# Uncertainty-aware policy sizing v1

`learning.uncertainty_sizing` requires a bootstrap return interval, stress
lower bound, explicit transaction-cost fraction, remaining risk budget, and
maximum allocation. It subtracts costs from both lower bounds, abstains if the
bootstrap net lower bound does not strictly clear the minimum edge hurdle or
the remaining risk budget is zero, and otherwise caps allocation by
`risk_budget / stress_loss_per_unit` and the configured maximum.

The calculation assumes the supplied bounds and cost fraction share the same
return units and horizon. It does not estimate those bounds, authenticate
stress scenarios, account for portfolio correlation or discrete lots, connect
to the allocator, or authorize trading. Inputs need independent calibration
before operational use.
