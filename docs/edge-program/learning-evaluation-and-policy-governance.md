# Learning, evaluation, and policy governance evidence

This note maps the learning and evaluation controls to their implementation and
focused acceptance suites. It records software behavior only; it does not claim
that any strategy is profitable or ready for live capital.

## Forecast evaluation (SL-15-06)

`forecasting/calibration.py` scores forecast distributions using CRPS, quantile
pinball loss, PIT, interval coverage/calibration, and sharpness. Comparisons to a
stationary-bootstrap null are handled by `forecasting/null.py`. The scoring
function reports measurements and does not infer a trading verdict from a raw
score. Acceptance coverage is in `tests/test_phase5_forecasting.py` and
`tests/test_phase5_walkforward.py`.

## Candidate-independent actions (SL-16-06)

`learning/hierarchy.py` always makes CASH and WAIT available, and makes CLOSE
available for existing positions independently of alpha candidates. This keeps
safe actions available when no candidate passes risk projection. See
`tests/test_learning_hierarchy.py`.

## Shadow-only updates and immutable history (SL-17-05, SL-17-15)

`learning/prequential.py` records shadow updates only after outcomes settle and
binds each update to its parent checkpoint, changed-parameter hash, cited
outcomes, version, timestamp, and reason. It rejects unsupported modes,
duplicate prediction/update records, and retrospective journal mutation. See
`tests/test_learning_prequential.py`.

## OPE evidence boundaries (SL-24-03, SL-24-08, SL-24-16)

`learning/off_policy.py` rejects unsupported actions or propensities and
insufficient weighted support, reports effective sample size and maximum
importance weight, and emits `NO_VALID_OPE` without unsupported estimates.
`learning/trajectory.py` labels replay-derived fills distinctly and prevents
them from being relabeled as observed fills. See `tests/test_learning_off_policy.py`,
`tests/test_learning_trajectory.py`, `tests/test_family_validation.py`,
`tests/test_forward_edge_champion_challenger.py`, and
`tests/test_phase2_replay.py`.

## Policy artifact and promotion controls (SL-25-01, SL-25-02, SL-25-10, SL-25-16)

`learning/policy_registry.py` stores immutable policy artifacts and append-only
status/evidence events. The artifact binds implementation, weights, reward,
training data, feature versions, risk caps, rights evidence, and evaluation
protocol. Generator actors cannot approve their own output; review eligibility
requires a human reviewer and approval digest. Rejected and blocked candidates
remain archived with their reason. See `tests/test_learning_policy_registry.py`,
`tests/test_forward_edge_champion_governance.py`,
`tests/test_forward_edge_champion_challenger.py`,
`tests/test_forward_edge_registry.py`, `tests/test_phase5_champion.py`, and
`tests/test_trial_preservation_audit.py`.

## Preregistered experiment identity (FB-2201)

`forward_edge/charter.py` binds the hypothesis, entry/exit rules, positive INR
risk budget, comparison set, prior-data cutoff, and minimum sample size into the
experiment charter. Protected registration and approval scopes reject missing
or changed preregistration. See `docs/edge-program/evaluation-identity-contract.md`,
`tests/test_evaluation_identity.py`, `tests/test_forward_edge_f00.py`, and
`tests/test_trial_preservation_audit.py`.

## Regime uncertainty (SL-23-16)

Missing or non-finite required regime inputs produce `REGIME_UNKNOWN`; the
risk-throttle fallback can abstain with zero risk. See
`tests/test_phase1_regime.py` and `tests/test_forward_edge_risk_throttle.py`.

