# Exit semantics and cross-asset acceptance contract

## Conservative intrabar resolution — FB-0468

When only OHLC bars are available and both stop-loss and take-profit are touched, the event order is unknown. `resolve_intrabar` chooses the adverse STOP outcome for long and short positions. It selects the observed stop or target when only one is touched and returns NONE when neither is touched. It does not choose the favorable order by hindsight.

Evidence: `src/financial_brain/strategies/execution_rules.py`; `tests/test_gap_exit.py`; `tests/test_algo_structure_exec.py`.

## Historical same-bar stop/target ambiguity — PA-04-12

When a historical OHLC bar reaches both stop and target and contains no event
ordering, `kernel.exit_scenarios._replay` records one ambiguous bar and exits
the remaining position at the adverse stop branch for both long and short
positions. It never credits the favorable target after the bar is observed.
Opening gaps are processed first, since the open is the earliest available
price in the bar. The result retains `ambiguous_bar_count` so a consumer can
exclude or separately analyze ambiguous paths.

Evidence: `src/financial_brain/kernel/exit_scenarios.py::_replay` and
`tests/test_kernel_exit_scenarios.py` (long and short collision regressions).

## Cross-asset trader exit acceptance matrix — FB-0490

The table-driven matrix exercises production logic for long/short stop and target inequalities, side-aware tick rounding, realized R-multiple, itemized Indian trading costs, expired-entry refusal, exact option contract identity, and mutual-fund NAV cutoff semantics. It invokes the existing strategy, cost, option, and scheme-calendar functions rather than reimplementing them in test helpers.

Evidence: `tests/test_trader_exit_acceptance_matrix.py`; `tests/test_kernel_fills.py`; `tests/test_four_node_edges.py`; `tests/test_paper_options_plan.py`; `tests/test_kernel_fund_transactions.py`.

Tests establish behavior for covered inputs and do not establish strategy profitability or complete exchange/broker execution fidelity.


## Legacy paper regression preservation — PA-17-08

The monthly strategy fixture preserves the prior target for a book whose November
return history is unavailable while allowing unaffected books to update. Missing
held returns remain incomplete rather than being imputed. The legacy intraday
adjudication fixture keeps all 51 source rows with absent exits classified as
`OPEN_UNKNOWN`; it does not infer fills or release P&L. Generated source and
runner dependency snapshots are checked with normalized line endings, and the
forward fixture path remains subject to F13/F17 paper-only, cost-buffer, and
availability-time gates.

Evidence: `tests/test_phase5_zoo.py`;
`tests/test_legacy_exit_adjudication.py`; `tests/test_source_inventory.py`;
`tests/test_forward_edge_tracker.py`; `tests/test_forward_edge_integrity_gates.py`;
`tests/test_forward_edge_session_runner.py`.


## Intraday quote outage and recovery with open inventory — PA-17-09

When a quote feed fails at flatten time, the intraday paper runner does not use
a cached mark to manufacture a fill. The position remains open and any last
known price is valuation-only; the session records an aborted/unresolved outcome.
If the feed recovers, execution may resume only through subsequent valid quotes
and the normal exit rules.

Evidence: `tests/test_phase5_intraday_runner.py` outage, failed-flatten, and
recovery regressions; `src/financial_brain/paper/intraday_runner.py`.


## Randomized strategy-family acceptance — PA-17-11

The family-validation regressions use fixed seeds to test multiple candidate
strategies against noise and permuted returns with familywise stationary-bootstrap
inference. A planted-signal control checks that the procedure can detect a
constructed effect. Passing these tests validates the simulation and decision
logic for the tested configurations; it does not establish prospective market
alpha or profitability. Promotion still requires the preregistered full candidate
family and eligible out-of-sample evidence.

Evidence: `tests/test_family_validation.py`;
`src/financial_brain/evaluation/family_validation.py`;
`src/financial_brain/forward_edge/evidence_stats.py`.
