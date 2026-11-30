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

The report function is not yet connected to the production forward-session or trader-cockpit reporting pipeline and has not been populated from actual paper-book session evidence. The checklist item remains **PARTIAL** until that integration and data coverage are established.
