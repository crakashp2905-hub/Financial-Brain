# Walk-forward probability calibration v1

`calibrate_walk_forward` supports binary Platt, isotonic, and temperature calibration over
explicit ordered windows. The caller supplies prior validation forecasts with matured outcomes
and a later evaluation window. The calibrator rejects outcomes whose availability reaches the
first evaluation forecast, model-hash mismatches, overlapping/out-of-order evaluation windows,
unmatured evaluation outcomes, and duplicate forecast identities. Calibration fits never use
the current window's outcomes. Low-support or single-class prior windows pass raw probabilities
through with an explicit `UNCALIBRATED_INSUFFICIENT_VALIDATION_SUPPORT` status.

Reports include raw and calibrated Brier scores, sample counts, model-bound calibrator hash,
forecast outputs, and an evidence hash. These scores evaluate probability calibration only;
they do not authorize a trade or establish net alpha. Integrating the transforms into live
research model pipelines and collecting evidence across asset classes remains outstanding.
