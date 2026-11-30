# Constrained-MDP Lagrangian objective v1

`learning.constrained_mdp` computes an optimization-only objective
`economic_reward - lambda * max(0, risk_cost - risk_limit)` and a projected
dual-ascent update for `lambda`. A separate immutable `hard_risk_reasons`
input controls action permission; the Lagrangian multiplier and objective can
never clear a hard governor reason. The receipt cannot authorize promotion.

This arithmetic module is not connected to the OMS governor or a learner,
does not calibrate the constrained cost or multiplier, and is not a safety
control by itself. Production action permission must continue to come from the
independent OMS/risk-gate path.
