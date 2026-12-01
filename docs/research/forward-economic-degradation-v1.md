# Forward economic degradation monitor v1

`forward_edge.economic_degradation` evaluates one cost-net excess observation per
unique completed session for an exact strategy and model hash. The caller supplies
the initially successful receipt, the rolling session window, and a frozen policy
with minimum sessions, Newey-West HAC lags, confidence multiplier, and minimum
acceptable net excess. The report hash binds the policy hash, ordered observation
digest, initial-success receipt, target model, interval, and action.

The monitor returns:

- `NOT_ACTIVE` when no prior-success receipt is supplied;
- `INSUFFICIENT_EVIDENCE` with `RESTRICT_ALLOCATION` below the preregistered
  session count;
- `HEALTHY` with `RETAIN` when the lower interval bound clears the frozen floor;
- `INCONCLUSIVE` with `RESTRICT_ALLOCATION` when the interval crosses the floor;
- `DEGRADED` with `DEALLOCATE` when the upper interval bound is at or below it.

Only a hash-valid `DEGRADED` decision for the currently active strategy and model
can request `NET_VALUE_DEGRADATION` rollback. Champion governance records the
decision digest in its durable event chain, enters `SAFE_HOLD`, blocks new entries,
and stages reconciliation for explicitly supplied open/unknown paper orders.

## Limits

The monitor treats input rows as session aggregates; it does not authenticate
broker fills, calculate benchmark excess, schedule itself, or load data from the
paper ledger. The prior-success receipt is hash-shaped but not verified by this
module. The full row payload is represented by a digest in the rollback event, so
the caller must retain the matching report and source data. A rollback does not
liquidate open positions, and unresolved orders remain blocked pending OMS
reconciliation. Threshold calibration, multiplicity control, regime-stratified
monitoring, durable report storage, and prospective alert-quality evaluation
remain outstanding. This module cannot establish profitability or authorize live
orders.
