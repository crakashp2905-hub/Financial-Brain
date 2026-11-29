# Sequential off-policy evaluation v1

## Scope

`financial_brain.learning.sequential_ope.evaluate_sequential_policy` evaluates a fixed
target policy from complete logged trajectories with full behavior and target action
distributions at every decision. It returns trajectory IS, per-decision IS and
per-decision self-normalized IS, with per-depth effective sample sizes and an
episode-level empirical-Bernstein interval for PDIS.

## Fail-closed rules

- Every transition must record identical, explicit eligible, behavior and target action
  sets. If a target action has positive probability but zero behavior probability, the
  evaluator returns `NO_VALID_OPE`.
- Propensities are checked as complete finite distributions, and the logged action must
  have positive behavior probability. Rows need unique decision IDs, causal reward
  maturity and a terminal marker only on the final transition of each episode.
- Cumulative importance ratios are not silently clipped. If a ratio exceeds the frozen
  limit, the evaluator abstains. Insufficient episodes, per-depth ESS or an excessive
  empirical-Bernstein radius also produce `NO_VALID_OPE` with no estimates.
- Rewards and horizons have frozen bounds. Results are research-only and cannot authorize
  model training, deployment or promotion.

## Limits and assumptions

The confidence interval treats complete episodes as independent; session/instrument
clustering must be handled by a higher-level evaluator before claims are made. Target
probabilities, action supports, evidence classes and source hashes are caller-supplied and
not independently authenticated. The evaluator does not repair missing propensities,
construct trajectories, validate economic reward definitions, or prove a policy's edge.
It is not wired into a conservative RL promotion gate or a prospective paper cohort.

## Verification

`tests/test_sequential_ope.py` covers TIS/PDIS/SNIS, full-support failure, cumulative
weight explosion, ESS and uncertainty abstention, episode/causality invariants and sparse
data behavior.
