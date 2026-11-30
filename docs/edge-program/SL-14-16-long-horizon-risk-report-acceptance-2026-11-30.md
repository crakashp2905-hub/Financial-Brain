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

The five-desk trader dashboard now accepts the canonical report, verifies its schema and content digest, includes it in the snapshot digest, and renders rolling/observed drawdown, underwater time, CVaR, cash drag, ruin estimate, evidence sufficiency, and source report hash. Tampered reports are rejected.

The report is still not assembled automatically from reconciled production forward-session history. Real long-horizon paper-book snapshots, cash weights, benchmark returns, and cash returns must be joined with point-in-time provenance and coverage before the full requirement is **COMPLETE**. The dashboard panel can show an explicitly insufficient short-history report and must not be interpreted as evidence of profitability.

## Additional verification

- `python -m pytest tests/test_forward_edge_trader_dashboard.py tests/test_forward_edge_performance_report.py -q`: 18 passed.
- Ruff and mypy pass on the dashboard integration.
- `git diff --check` passes.
