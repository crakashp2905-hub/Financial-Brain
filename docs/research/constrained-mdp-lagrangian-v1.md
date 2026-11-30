# Constrained-MDP Lagrangian objective v1

`learning.constrained_mdp` computes an optimization-only objective
`economic_reward - lambda * max(0, risk_cost - risk_limit)` and a projected
dual-ascent update for `lambda`. `fit_constrained_tabular_iql` feeds that
objective into the existing logged-support IQL learner. It requires an
independently supplied, complete hard-governor result for every observed
state/action. After fitting, only actions whose independent reason tuple is
empty retain probability; if all actions are blocked, the eligible distribution
is empty. A missing gate result fails closed. The Lagrangian multiplier and
objective cannot clear a hard governor reason. Reports remain research-only
and cannot authorize promotion.

The research adapter is not a substitute for the OMS governor and does not
call the order gate itself. At order entry, production permission continues to
come exclusively from the independent OMS/risk-gate path. Constraint definitions,
multiplier schedules, and policy benefit still need prospective paper evaluation
before any research finding is credible; neither model output authorizes trading.
