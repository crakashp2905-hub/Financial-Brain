# Economic n-step TD targets v1

`learning.n_step.build_n_step_target` composes chronologically contiguous
after-fee transitions up to a frozen horizon. It stops at the original session,
contract settlement, episode, or risk boundary and never bootstraps across that
boundary. If the n-step horizon completes without termination, a finite supported
bootstrap value is required.

Per-step fees are subtracted once. A terminal row with an outstanding signed
position requires explicit resolved liquidation gross P&L and liquidation fees;
an unresolved mark/settlement blocks the target. The target binds source hashes,
sequence, horizon, discount, fees, liquidation and bootstrap in its digest.

This is a mathematical target builder, not an episode simulator. Callers still
need to source the rewards, fees, session/contract boundary and liquidation
value from the canonical accounting and instrument lifecycle. It is not wired
to the quote archive or paper-runner trajectory ingestion, and it does not
establish policy performance.
