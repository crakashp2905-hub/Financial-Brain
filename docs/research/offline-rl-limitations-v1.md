# Offline RL limitation: observed markets do not reveal arbitrary action outcomes

## Failure statement

Offline observations record the market path and outcomes of actions that were
actually selected and executed. They do not reveal what would have happened if
the strategy had taken a different action. In general, the counterfactual reward
and subsequent market/account state for an arbitrary new trading action are not
identifiable from observational data alone.

An observed bar or quote does not establish that a hypothetical order would
have filled at that price. A changed order can alter queue position, partial
fills, spread paid, slippage, fees, market impact, inventory, margin, and later
eligible actions. For options, a different contract changes quote coverage,
depth, lifecycle, expiry and payoff. Replaying the same later price path after a
different action assumes away those effects; the result is a simulator
counterfactual, not an observed return.

## What can be estimated, and under which assumptions

Logged-policy OPE can estimate a target policy only when the behavior policy and
its action probabilities were legitimately recorded before/at each decision,
the target actions have behavior support (positivity), outcomes and costs are
resolved, and the state/action/reward definitions are consistent. Sequential
estimates also require valid episode boundaries, matured rewards, and dependence
handling. These assumptions do not recover outcomes for actions that had zero
behavior probability, nor do they automatically account for market impact from
interfering orders.

Behavior cloning estimates action agreement; it does not estimate economic
performance for actions the clone did not take. A simulator can explore
counterfactual actions only under its explicit fill, queue, latency, cost, and
market-impact assumptions. Simulator results must remain labeled as simulator
evidence and be stress-tested; they cannot be relabeled as actual fills.

## Required system behavior

- Missing behavior propensities, missing support, unresolved fills, missing
  quote coverage, or incomplete rights evidence must produce no valid OPE rather
  than a guessed return.
- Logged-action outcomes, historical replay, local paper, independently
  attested forward results, and simulator rollouts must remain distinct evidence
  classes.
- Unsupported actions must be blocked or fall back to a supported behavior
  action/CASH; a high predicted Q value cannot manufacture evidence.
- No offline-RL metric, replay, or simulator result alone authorizes paper-book
  promotion, broker use, or live capital.

This limitation is structural, not a missing optimization trick. The remedy is
better prospective randomized/shadow logging where permitted, valid support,
reliable execution evidence, conservative simulators, and forward validation;
it is not to treat a fitted value function as observed counterfactual truth.
