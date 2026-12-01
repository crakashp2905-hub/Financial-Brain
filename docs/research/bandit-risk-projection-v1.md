# Bandit risk projection v1

`select_arm()` in `financial_brain.learning.bandit_policies` applies a typed
`TradeDecision` from the canonical paper-trade admissibility governor to every
non-cash action in the proposal's logged support. Only `DecisionState.TRADE`
survives. A denied selected offline action maps to CASH; a denied shadow candidate
is suppressed. The result carries the original proposal, per-arm blocked reason
codes, hashes of the risk verdicts, and a deterministic decision hash.

Probability mass for denied arms is redirected to CASH, so the output remains a
normalized behavior distribution suitable for later evaluation. `CASH` remains in
the support even when it has zero probability. The projection always reports
`physical_execution_authorized = false`.

This helper is not yet called by the production paper runner or all bandit entry
points. The runner must persist the proposed and projected receipts and must pass a
decision-time `TradeDecision` for every supported non-cash action. Thus SL-11-09
remains PARTIAL until end-to-end wiring and durable evidence are verified.
