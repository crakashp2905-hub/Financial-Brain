# Risk-aware contextual option bandit v1

## Scope

`financial_brain.learning.options_bandit.ContextualOptionBandit` is a research component for
choosing among exact, long-premium CE/PE candidates and an always-available `NO_TRADE` action. It
does not call the broker or paper order runner, write options, build directional signals, or claim
profitability. The strategy remains unavailable until a separate integration is reviewed.

## Frozen policy inputs

- Versioned feature-schema, reward-definition and cost-schedule SHA-256 references. Forecast
  alpha and realized rewards must use the reward basis identified by the same immutable definition.
- A positive holding horizon in trading sessions. Every horizon has its own ridge model and
  resolved-outcome count; rewards never update another horizon.
- Exact contract/action identity, CE/PE right, proposed lots, visible ask depth, fresh observed
  bid/ask, quote observation and availability times, and the quote-event SHA-256.
- Forecast net-alpha in basis points, premium loss and stress loss in INR.
- Frozen risk, spread, quote-age, edge, uncertainty, ridge, propensity-clipping and randomization
  limits in `OptionBanditConfig`.

The selector abstains during cold start. A horizon can warm only from outcomes of a frozen,
explicitly logged baseline policy with known action probabilities, exactly matched horizon,
prospective quote-backed outcome evidence, and a source-event hash. Historical replay and synthetic
fixtures cannot warm or update the model.

## Decision rule

For each candidate that passes quote, depth and hard loss caps, the horizon-specific linear model
produces a predicted net return and ridge uncertainty scaled by a predeclared reward-noise level in
basis points. The score is a conservative research bound, capped by the separately supplied
forecast net alpha, less a fixed penalty
proportional to the larger of premium-loss or stress-loss budget utilization. The arm enters the
action support only if this score clears the configured hurdle. `NO_TRADE` remains in support, and
epsilon-greedy probabilities are written into the immutable decision receipt. Sampling is
deterministic for a configured seed and decision ID.

The reward-noise level is a frozen assumption, not empirically calibrated uncertainty; the model
also bounds feature magnitudes and absolute reward bps to reduce numerical and corrupted-input
risk.

On a mature selected-arm outcome, the feature vector and net reward update only its horizon model
with inverse-propensity weighting clipped at a frozen maximum. Repeated updates are rejected.
`evaluate_policy()` reuses the repository's explicit support-checked IPS/SNIPS/DR evaluator, but
returns point estimates only; it does not supply clustered uncertainty or sequential-policy OPE.

Each receipt binds all candidate snapshots, quote hashes, scores, action support, behavior
propensities, horizon count, model hash, and policy-config hash. The prototype holds its logs and
model in process memory (`durable: false`); callers must persist receipts and outcomes in an
append-only store before any restartable paper-runner integration.

## Current acceptance and remaining work

Synthetic tests cover horizon isolation, cold start, quote/depth/spread and risk rejection,
propensities, receipt hashing, forward-evidence-only updates, duplicate rejection, and behavior
support refusal. No authorized prospective options cohort, real execution integration, durable
recovery, dependence-robust uncertainty, or promotion gate is included. The checklist item remains
PARTIAL until those are independently evidenced.
