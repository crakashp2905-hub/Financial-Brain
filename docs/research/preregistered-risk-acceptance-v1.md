# Preregistered risk acceptance v1

The forward_edge.risk_acceptance module binds a UTC registration timestamp and
first eligible session to seven explicit limits: peak-to-trough drawdown, worst
scenario loss in INR, operational error count, maximum quote age, concentration,
gross exposure, and absolute net exposure. The registration digest includes every
limit. A session observation is rejected if it predates registration, if the
evaluation timestamp precedes the supplied session-close timestamp, or if any
required measure is missing or invalid.

The output is PASS only when every measure is at or below its frozen threshold.
Any breached measure yields FAIL; the report hash includes the plan hash, all
thresholds, and observed values. The evaluator has no order-routing permission.

## Limits

This is a policy and scorecard contract, not a live governor. It is not yet wired
to the canonical paper ledger, risk engine, option scenario generator, Kite quote
stream, or economic promotion gate. Callers supply scenario losses, operation
counts, concentration, and exposures; their source quality and completeness are
not independently attested. There is no universal risk limit suitable for every
instrument or horizon, so values must be justified and approved per cohort.
