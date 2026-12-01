# Offline evaluation channel separation v1

The learning package exposes two distinct result types and entry points:

- `evaluate_logged_actions()` accepts immutable transitions and matching
  rights/quote eligibility receipts. It summarizes only rewards attached to the
  action actually logged in each transition.
- `run_simulator_counterfactual_rollout()` accepts a fixed action sequence and
  timestamped quotes, then simulates those actions through
  `DiscretePaperEnvironment` with its configured fees, spread, slippage, cash,
  and inventory rules.

The logged channel labels itself `OBSERVED_LOGGED_ACTIONS_ONLY`; the simulator
channel labels itself `SIMULATOR_COUNTERFACTUAL_ONLY`. The APIs do not accept
each other's primary evidence inputs, and their reports are separate types with
independent hashes. Fixture/synthetic transitions cannot be reported as logged
market evidence. A simulated profit is not an observed return or a strategy
performance claim.

Contract tests verify both channel types, fee-aware simulator outcomes, rights
gating on the logged channel, and rejection when inputs are sent to the wrong
channel. Production session-runner data wiring remains a separate checklist
requirement.
