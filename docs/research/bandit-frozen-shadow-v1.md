# Frozen bandit shadow replay v1

`evaluate_frozen_shadow()` replays an immutable policy receipt stream against two
controls using the same prospective, quote-backed virtual-arm outcomes. Each arm
outcome separates gross return and transaction costs; net bps are calculated as
gross minus costs under one pinned cost schedule. Historical, synthetic, unquoted,
missing-arm, and mixed-cost inputs fail closed.

The frozen policy action is checked against its decision-time eligible support.
The equal-weight control averages current eligible non-cash arms at equal notional.
The best-past-arm control uses only arm outcomes whose maturity time is no later
than the current decision time; it chooses CASH until at least one previously
matured arm has positive mean net return. Current/future rewards cannot influence
that decision. Results include per-decision returns and a deterministic report hash.

The replay is not yet fed by the production paper runner, and virtual outcomes for
every eligible arm must be supported by the user's observed quote/paper book evidence.
This implementation is a reproducible evaluator, not evidence of profitable edge or
an autonomous trading authorization. SL-11-10 remains PARTIAL pending that wiring.
