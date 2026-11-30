# Behavior-cloning baselines v1

`fit_behavior_cloners()` fits two discrete action classifiers from immutable
`Transition` rows: a standardized multinomial logistic regression baseline and
a standardized two-hidden-layer MLP. Each row must have a matching
`TransitionRewardEligibility` receipt bound to the transition hash, an eligible
quote/data-rights outcome, a mature reward known by the frozen dataset cutoff,
a finite numeric state, and a chosen action contained in that decision's logged
feasible support. Duplicate decisions, changed feature schemas, unsupported
actions, synthetic stress, and deterministic fixtures are rejected.

The model manifest binds sorted transition and eligibility hashes, policy
versions, feature schema, as-of date, random seed, and estimator parameters.
Prediction intersects model classes with the current eligible action set,
renormalizes probabilities over that support, and selects only among feasible
actions. When no trained action is currently feasible, it selects `NO_TRADE`,
`CASH`, or `HOLD` if available; otherwise it abstains.

This is behavior imitation only. It does not imply profitability or estimate
the outcome of actions that the historical behavior policy did not take. The
repository currently has no authorized real action-labeled training corpus, so
synthetic contract tests establish interface and fail-closed behavior only.
Temporal validation, calibration, coverage, turnover, and economic evaluation
are separate acceptance work under SL-12-03.
