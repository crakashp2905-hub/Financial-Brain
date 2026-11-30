# Policy-collapse diagnostics v1

`learning.policy_collapse` analyzes an ordered, typed policy stream and reports
constant-action concentration, maximum gross leverage, mean turnover, trade
action rate, and position-to-zero events without an explicit EXIT or
liquidation reason. Thresholds are explicit and configurable. The stream and
thresholds are hash-bound into the diagnostic receipt.

This module reports configured warnings; it does not infer strategy intent,
validate the truth of supplied equity/exposure/fill data, or automatically
pause a connected trader. The diagnostic is not a profitability measure. A
production integration still needs event-source reconciliation, threshold
calibration, alert delivery, and verified pause/recovery behavior.
