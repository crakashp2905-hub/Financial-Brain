# Contextual execution bandit v1

## Scope

`financial_brain.learning.execution_bandit.ContextualExecutionBandit` is a research-only
contextual policy for selecting a caller-defined execution arm for an already approved
parent order. It ranks timing/limit/participation variants from separate per-action ridge
models. It is not an alpha generator, execution simulator, broker adapter, paper-runner
integration, or permission to trade.

## Decision contract

- The caller supplies a frozen feature vector per action, an explicit support decision and
  its reason, a fresh quote event hash, and the positive cost of missing the approved
  parent. Unsupported actions never enter the logged action support.
- The receipt records the exact support set, behavior propensities, per-action warm-up
  counts, action feature snapshots, quote hash, configuration hash and receipt hash.
- A fixed deterministic exploration schedule makes propensities reproducible. Supported
  cold actions remain in the support set, and the missed-parent penalty prevents no-action
  from being treated as costless.
- Updates score supplied fills through `execution_reward.score_execution`: signed arrival
  shortfall, fees, partial-fill residual and explicit alpha-decay penalty all enter the
  reward. Missing fills therefore receive a penalty. Late fills are rejected by that
  scorer because they breach the declared execution window.
- Training accepts only prospective observed-session or independently attested forward
  evidence. Replay and fixture evidence cannot update the model. The selected action's
  behavior propensity is used with a frozen clipping bound.

## Current limits

This is an in-memory policy. Decisions and outcomes do not survive process restart; there
is no append-only durable receipt ledger, order-state reconciliation, parent-order adapter,
or integration with the forward paper session. The caller's support assertion, quote hash,
evidence class, source-event hash, feature semantics and cost-schedule hash are not
independently authenticated here. The model is a ridge point estimator: it does not supply
calibrated uncertainty, off-policy confidence intervals, sequential OPE, multiplicity
control, or capacity analysis. No clean prospective execution cohort has been evaluated.

## Promotion requirements

Before use beyond research, bind the policy to an immutable feature/action registry and
cost schedule, persist every decision and outcome atomically with paper OMS events, reconcile
all fills and cancellations, validate quote/depth support and late-fill behavior, establish
prospective baseline coverage for every action, and evaluate a protected cohort with
dependence-robust uncertainty and multiplicity control. Until then `summary()` reports
`research_only`, `durable=false`, `paper_runner_integrated=false`, and
`promotion_authorized=false`.

## Verification

`tests/test_execution_bandit.py` covers support exclusion, propensity logging, cold action
exploration, no-fill and partial-fill penalties, stale quote rejection, duplicate outcome
rejection, replay-training rejection, maturity ordering and explicit research-only status.
