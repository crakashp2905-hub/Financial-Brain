# Strategy cost preflight v1

`research.strategy_cost_preflight.estimate_cost_preflight` estimates a conservative round-trip cost envelope from an explicit, effective-dated schedule and a separately sourced strategy concept. No current Indian tax/brokerage rates are hard-coded.

Each schedule is bound to a market and instrument class, effective dates, a source SHA-256, maximum fixed fee per order, and named per-side bps for brokerage, exchange transactions, regulatory charges, taxes, spread, slippage and market impact. Where a component is not applicable, its source-backed value should be explicitly zero. Rates are conservative one-way maxima; the estimator doubles them for entry and exit and adds two maximum fixed fees relative to the proposed notional.

The concept supplies order notional, average daily traded value, maximum participation, forecast bars, bar/session duration, expected round trips per session and an optimistic gross-edge upper bound per bar with its basis and source hash. The result includes round-trip cost upper bound, minimum horizon bars, maximum horizon-compatible round trips per session, daily INR cost bound, participation, assumed net upper bound, explicit rejection reasons and provenance hashes.

The preflight rejects concepts when the conservative cost bound exceeds the explicitly optimistic gross-edge bound over the forecast horizon, when estimated turnover exceeds the configured participation cap, or when the requested round-trip rate exceeds the minimum-horizon capacity. `PASS_ASSUMPTIONS_ONLY` means only that these supplied assumptions pass the static screen; it does not establish fills, realized P&L, positive expected value, or profitability. Missing/wrong-scope/effective-date cost schedules fail closed as `INCOMPLETE_INPUTS`.

This static model does not replace broker-specific order simulation, intraday depth/impact calibration, tax/accounting reconciliation, or prospective paper results. Focused tests are in `tests/test_strategy_cost_preflight.py`.
