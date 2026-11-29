# Feature stability monitor v1

`evaluate_feature_stability` compares non-overlapping reference and current date windows
for each feature/instrument/regime/provider tuple. It excludes values whose availability
clock is after the report's `as_of`. The report includes cohort sizes, missing-value
counts, PSI based on reference-only quantile edges, standardized mean shift using
reference dispersion, missingness-rate change, and explicit alert reasons. Groups below
the minimum cohort size are `INSUFFICIENT_DATA`, never treated as stable.

Thresholds and date windows are explicit inputs and are copied into the report. `ALERT`
is an operator-facing diagnostic only; the monitor cannot initiate retraining or alter
trading decisions.

## Limits

Thresholds have not been calibrated by feature family, and the monitor is not scheduled
or wired into model promotion, feature stores, or the trader cockpit. It reports
univariate distribution drift; it does not prove causal degradation, forecast loss,
alpha decay, or economic harm. Multiplicity control across many monitored groups and
prospective alert-quality validation remain open.
