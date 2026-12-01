# Bandit arm catalog

The closed core catalog contains `CASH`, `H005`, `H003`, and `P3`. CASH is
always available. The three historical research candidates remain unavailable
unless an explicit eligibility receipt accompanies the declaration. Additional
desk actions must use `EXTERNAL:<desk>` identities and also carry an eligibility
receipt. The registry exposes available arms but never selects one, so a policy
can abstain in cash instead of being forced to trade.

This catalog checks receipt shape and records the digest; it does not verify
receipt signatures or certify eligibility itself. It must be connected to the
protected strategy/desk eligibility service before bandit actions can rely on
these declarations.
