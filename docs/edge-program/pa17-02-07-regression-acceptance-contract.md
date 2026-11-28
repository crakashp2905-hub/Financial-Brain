# PA-17-02 through PA-17-07 regression acceptance contract

## PA-17-02 — cross-asset clock leakage

Publication, availability, decision and completed-bar clocks are checked for cross-asset events. A future or not-yet-available observation must be rejected.

Evidence: `tests/test_forward_edge_market_events.py`; `tests/test_forward_edge_session_runner.py`.

## PA-17-03 — point-in-time identity and corporate actions

Ticker/ISIN changes, delisted/relisted symbols, index membership snapshots, split mapping, future as-of visibility and restatements preserve the historical identity available at the decision date.

Evidence: `tests/test_kernel_instrument_history.py`; `tests/test_kernel_lineage.py`; `tests/test_phase1_corpact.py`; `tests/test_phase0.py`.

## PA-17-04 — option contract and quote mutation rejection

Option input validation rejects wrong contract identity, invalid or crossed prices, non-finite Greeks, expired contracts, wrong lot size and wrong option right.

Evidence: `tests/test_paper_options_plan.py`; `tests/test_option_surface.py`; `tests/test_kernel_options.py`; `tests/test_paper_options.py`.

## PA-17-05 — accounting conservation

Seeded property cases exercise cash, units, partial equity fills/exits, charges, splits, distributions and option spread settlement against independent accounting identities. These deterministic properties do not replace broad production account reconciliation.

Evidence: `tests/test_accounting_property_invariants.py`; `tests/test_derivatives_subledger.py`.

## PA-17-06 — durable-write crash recovery

Crash injection covers restart at each staged journal/outbox boundary, including after quote and before intent, after fill booking, before receipt acknowledgement and during unknown-order reconciliation. Replay must preserve exactly-once economic events or leave state explicitly unknown for reconciliation.

Evidence: `tests/test_forward_edge_f14.py`; `tests/test_forward_edge_session_runner.py`.

## PA-17-07 — concurrent loss latch enforcement

Concurrent desk loss events produce one valid durable latch; retries are idempotent. Critical loss/operational reasons remain latched across restart and cannot be overridden through repeated entry calls.

Evidence: `tests/test_persistent_killswitch.py`; `tests/test_forward_edge_session_runner.py`.
