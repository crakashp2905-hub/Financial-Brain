# Offline-RL research and shadow promotion gate v1

The offline-RL gate requires an independent OOS report receipt before it leaves
`RESEARCH_ONLY`. Passing independent OOS advances only to `SHADOW_ONLY`.
Advancing to `HUMAN_REVIEW_REQUIRED` requires a prospective forward report,
explicit forward pass, and cost reconciliation. Optional human approval evidence
is recorded but does not change the stage to execution-authorized.

The gate always returns `live_execution_allowed: false`. Live broker permission,
production release, and capital allocation remain separate controls.

This helper is not yet integrated into `PolicyRegistry` or the full offline-RL
training path. Treat it as an explicit gate contract, not a globally enforced
authorization boundary, until all registry transitions and policy consumers
require its receipt.
