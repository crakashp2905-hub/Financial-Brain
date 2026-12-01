# Uncertainty-aware risk-budget optimizer v1

`financial_brain.portfolio.risk_budget_optimizer.optimize_risk_budget` returns a
long-only research allocation under a hard portfolio-volatility and gross-exposure
limit. It maximizes a lower-confidence expected excess-return estimate, less quadratic
risk aversion and explicit turnover cost:

```text
conservative_return[i] = expected_excess[i] - confidence_z * estimation_se[i]
objective = conservative_return @ weight
            - risk_aversion/2 * weight' covariance weight
            - turnover_cost @ abs(weight - previous_weight)
```

The optimizer requires the expected-return estimates, standard errors, covariance,
turnover costs and risk budget to use one aligned horizon. It rejects non-finite or
misaligned inputs, asymmetric/indefinite covariance, negative standard errors, and
failed numerical convergence. Risk budget, gross budget and per-sleeve maximum weights
are hard constraints. Zero allocation remains feasible and provides the cash baseline.

This is not an alpha estimator or an execution instruction. It does not establish that
the input estimates are calibrated, that transaction costs are complete, or that the
chosen portfolio is profitable. Short-enabled allocation remains governed by the separate
signed-weight feasibility primitive. Prospective paper validation, allocation turnover
ablations, and source/protocol governance remain required before any use as a trading gate.

Focused verification is in `tests/test_risk_budget_optimizer.py`.
