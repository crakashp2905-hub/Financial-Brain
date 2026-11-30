# Shadow exploration authorization v1

`select_authorized_shadow_observation()` runs seeded epsilon-greedy only after an
effective, reviewed authorization binds an experiment, paper-account scope, allowed
arms, frozen policy, rationale, expected observation count, reviewer, and approval
reference. Every declared source must have current `PAPER_SIMULATION` and
`PROSPECTIVE_PAPER_CAPTURE` permissions on the India market session date. Unknown,
denied, missing, expired, future-reviewed, or out-of-scope permissions fail closed.

The output contains only an observation candidate and its behavior probabilities. It
has no selected/tradable action and always sets physical execution authorization to
false. The authorization and decision hashes bind the permission references and
policy receipt.

The permission records are externally supplied review attestations. This code checks
their declared scope; it cannot verify their truth or decide legal compliance. The
production paper session runner still needs to enforce and persist these receipts, so
SL-11-15 remains PARTIAL.
