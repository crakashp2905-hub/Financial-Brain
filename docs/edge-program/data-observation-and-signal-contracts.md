# Data observation and signal contracts

## AMFI history window and permission boundary — FB-0306

The provider adapter bounds every requested historical window to at most 90 calendar days and splits wider requests into contiguous windows. The history runner requires source identity and current source-specific RESEARCH and RETENTION permissions before calling the adapter; it does not infer data rights or provider endpoints. This enforces the declared request limit without attempting to bypass it.

Evidence: `src/financial_brain/providers/amfi.py`; `tests/test_amfi_history_windows.py`. An authorized external AMFI history adapter/acquisition is not claimed.

## NAV returns and TER treatment — FB-0317

Returns derived from published NAV ratios are labeled `TER_ALREADY_REFLECTED` and accept no TER deduction input. TER is accepted only in a separate forward gross-return projection and labeled `TER_APPLIED_SEPARATELY` / `FORWARD_ONLY`. IDCW cash and reinvestment events are handled independently, avoiding double deduction from observed NAV returns.

Evidence: `src/financial_brain/research/mf_return_accounting.py`; `tests/test_mf_return_accounting.py`.

## Immutable trader signal envelope — FB-0401

`TraderSignal` is an immutable typed envelope for signal UUID, desk, strategy ID/version/hash, instrument, side, as-of/decision/expiry timestamps, evidence tier, and source hash. Construction validates formats, domains, timezone-aware clocks, non-future as-of time, and expiry after decision time. This defines the signal contract; it does not claim all strategy emitters have been migrated to it.

Evidence: `src/financial_brain/kernel/trader_signal.py`; `tests/test_trader_signal.py`.
