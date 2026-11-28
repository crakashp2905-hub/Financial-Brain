# Exit semantics and cross-asset acceptance contract

## Conservative intrabar resolution — FB-0468

When only OHLC bars are available and both stop-loss and take-profit are touched, the event order is unknown. `resolve_intrabar` chooses the adverse STOP outcome for long and short positions. It selects the observed stop or target when only one is touched and returns NONE when neither is touched. It does not choose the favorable order by hindsight.

Evidence: `src/financial_brain/strategies/execution_rules.py`; `tests/test_gap_exit.py`; `tests/test_algo_structure_exec.py`.

## Cross-asset trader exit acceptance matrix — FB-0490

The table-driven matrix exercises production logic for long/short stop and target inequalities, side-aware tick rounding, realized R-multiple, itemized Indian trading costs, expired-entry refusal, exact option contract identity, and mutual-fund NAV cutoff semantics. It invokes the existing strategy, cost, option, and scheme-calendar functions rather than reimplementing them in test helpers.

Evidence: `tests/test_trader_exit_acceptance_matrix.py`; `tests/test_kernel_fills.py`; `tests/test_four_node_edges.py`; `tests/test_paper_options_plan.py`; `tests/test_kernel_fund_transactions.py`.

Tests establish behavior for covered inputs and do not establish strategy profitability or complete exchange/broker execution fidelity.
