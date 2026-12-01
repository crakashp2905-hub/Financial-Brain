# SL-14-02 source-bound quantile critic

## Implemented contract

The existing deterministic linear quantile critic now has a chronological data path from the reconciled paper-ledger risk report. `quantile_training_rows_from_risk_report` forms lagged feature vectors from prior-session net return, benchmark return, cash weight, and cash return; current-session net return is the label. Each row binds the feature and label source hashes, and requires the feature sources to have been available strictly before the label close.

`fit_chronological_quantile_critic` uses only rows strictly before a frozen validation date for fitting. It evaluates the later holdout with quantile-Huber loss and empirical quantile coverage, labels small validation samples INSUFFICIENT, and never authorizes promotion. Existing numeric checks, frozen return bounds, clipped predictions, and ordered quantile outputs remain enforced. Training dataset hashes include row dates and provenance.

Critics can be exported and restored as deterministic integrity-checked checkpoints. The loader rejects changed payloads, invalid dimensions, malformed quantile levels, non-finite coefficients, out-of-order quantiles, or a checkpoint that claims promotion authority.

## Verification

- `python -m pytest tests/test_quantile_critic.py tests/test_learning_risk_distribution.py tests/test_forward_edge_runner_risk_report.py tests/test_forward_edge_performance_report.py tests/test_forward_edge_trader_dashboard.py -q`: 41 passed.
- The SQLite-backed runner integration creates five closed sessions, derives the report and lagged critic dataset, fits a chronological holdout, and publishes the report through the cockpit.
- Tests cover look-ahead rejection, report tampering, source binding, financial bound clipping, checkpoint round-trip, and checkpoint tampering.
- Ruff, mypy, and `git diff --check` pass.

## Scope limit

This is an in-house linear baseline for research. The report supplies calibration diagnostics but does not establish market-wide calibration, a learned trading edge, strategy promotion, or live-order authorization. Actual Kite/paper histories must be supplied to obtain economically meaningful validation.
