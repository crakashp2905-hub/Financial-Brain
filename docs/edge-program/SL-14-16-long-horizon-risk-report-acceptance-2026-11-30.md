# SL-14-16 long-horizon risk report acceptance

## Implemented

`build_long_horizon_risk_report` in `src/financial_brain/forward_edge/performance_report.py` publishes rolling-window maximum drawdown, observed maximum drawdown, underwater session count/fraction and longest underwater run, historical 95% CVaR loss, cash drag in INR, and a seeded circular-block-bootstrap ruin probability with a Wilson Monte Carlo interval.

Inputs require a complete chronological scheduled-session series, opening equity, cash weight, benchmark return and cash return. Short histories are labeled `INSUFFICIENT`; rolling drawdown and ruin probability are reported as unavailable when their history thresholds are not met. The ruin estimate is explicitly conditional on the observed history and is not a guarantee.

## Verification

- `python -m pytest tests/test_forward_edge_performance_report.py -q`: 6 passed.
- `ruff check src/financial_brain/forward_edge/performance_report.py tests/test_forward_edge_performance_report.py`: passed.
- `mypy src/financial_brain/forward_edge/performance_report.py`: passed.
- `git diff --check`: passed.

## Remaining integration

`ForwardSessionRunner.build_long_horizon_risk_report_from_ledger` now assembles each return series from the selected ledger's persisted, complete daily close reports. It requires exactly one closed/reconciled session for each expected exchange date; verifies the report and reconciliation hashes; checks OMS/accounting cash, charges, and positions agree; and refuses fixture-only or incomplete books. Flat no-trade cash sessions are retained as zero-return observations when cash and capital reconcile.

For every expected date, the caller must provide benchmark and cash returns with source ID, SHA-256, and availability time. The runner rejects missing/extra coverage, wrong benchmarks, malformed evidence, and any observation unavailable by the paper-session reconciliation time. It derives net return from consecutive reconciled marked-equity snapshots and estimates daily cash weight from the mean opening/closing cash-to-equity ratios; that basis, net return, equity, cash weight, benchmark return, cash return, and all source identities/hashes are retained in per-session report evidence.

The canonical report retains paper close and market-return source IDs/hashes. The five-desk trader dashboard verifies the report schema and digest, includes it in the dashboard snapshot digest, and renders rolling/observed drawdown, underwater time, CVaR, cash drag, ruin estimate, evidence sufficiency, and report hash. Tampered reports are rejected. Its short-history status remains explicit; the metrics are not a profitability claim.

The end-to-end capability is complete. No actual long-horizon user paper history or live Kite benchmark archive was present in the repository to assert realized performance; the report stays gated until the operator supplies a complete date series and point-in-time return evidence.

## Additional verification

- `python -m pytest tests/test_forward_edge_trader_dashboard.py tests/test_forward_edge_performance_report.py -q`: 18 passed.
- `python -m pytest tests/test_forward_edge_runner_risk_report.py tests/test_forward_edge_performance_report.py tests/test_forward_edge_trader_dashboard.py -q`: 22 passed, including persisted runner closes through the long-horizon builder and rendered dashboard.
- Ruff and mypy pass on the dashboard integration.
- `git diff --check` passes.
