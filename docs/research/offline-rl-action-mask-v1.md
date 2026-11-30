# Offline-RL action mask v1

`learning.action_mask.build_action_mask` filters candidate actions using an
explicit point-in-time context: tradable instrument IDs, permitted order types,
session close, per-contract expiry, remaining max-loss budget, and maximum
resulting concentration. Candidate actions also declare the minimum remaining
time and incremental max loss they require. The report records all mask reasons
and binds them to a decision-context hash.

The `CASH` action is mandatory and cannot be masked; if every trade action fails,
the report is CASH-only. This prevents an offline policy from selecting a
non-tradable instrument, a disallowed order, an action too near a boundary, or an
action outside the supplied loss/concentration budgets.

This helper consumes caller-provided context and does not query the authoritative
instrument rules or risk governor. It is not yet connected to the paper runner
or an offline-RL policy consumer. Production enforcement must source and bind
those inputs to the exchange calendar, effective-dated instrument contract, and
portfolio risk ledger before treating a mask as executable eligibility.
