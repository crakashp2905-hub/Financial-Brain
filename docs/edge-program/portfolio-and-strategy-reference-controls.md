# Portfolio and strategy reference controls

This note records reproducible repository controls, not strategy performance.

## H005 fixed baseline (SL-18-07)

`paper/zoo_edges.py::h_targets` selects the fixed H005 baseline using eligible
industries ranked on six-month return, a minimum industry breadth, the top 20
names by 12-1 momentum, and equal weights. Industry membership is point-in-time
filtered so rows first observed after the signal-date close cannot influence
selection. The baseline remains a research reference; this is not evidence of
profitability. See `tests/test_zoo_h_targets.py`.

## Feasible portfolio projection (SL-22-01)

`portfolio/constraints.py::project_feasible_weights` projects sleeve weights
within long-only or short-enabled bounds, gross/net exposure budgets, and
cash-feasible constraints while retaining signed exposure accounting. Invalid
limits fail closed. Regression coverage spans
`tests/test_portfolio_constraints.py`, `tests/test_phase5_risk_controls.py`,
`tests/test_capital_allocator.py`,
`tests/test_forward_edge_capital_allocation.py`, and
`tests/test_portfolio_stress.py`.

## Release promotion boundaries (SL-18-20)

`forward_edge/release.py::highest_label` withholds forward verification until
independent custody, a promotion-grade verdict, and the declared minimum
verified-session threshold are present. Live release additionally requires
broker rehearsal, compliance, and owner approval. Missing evidence cannot be
replaced by an in-sample result. See `tests/test_forward_edge_integrity_gates.py`
and related `tests/test_forward_edge_*` gate suites.

