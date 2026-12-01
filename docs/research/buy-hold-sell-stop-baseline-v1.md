# Deterministic buy/hold/sell and fixed-exit baseline

`BuyHoldSellStopBaseline` is a deterministic, long-only paper policy for matched
baseline episodes. Its versioned inputs are a signal feature, buy and sell
thresholds, current and entry prices, held-bar count, fixed stop-loss and
take-profit fractions, maximum holding bars, and fixed quantity. For a flat
position it enters only at or above the buy threshold. For an open long, exit
precedence is stop loss, take profit, time stop, then sell threshold; otherwise
the policy holds. Missing signal data abstains while flat and holds while
invested. Missing exit data holds with an explicit reason code.

Use `run_baseline_episode` with the same frozen cohort, point-in-time
observations, and paper simulator stepper used by the strategy being compared.
The policy itself does not model fills, fees, slippage, or market impact; those
must be charged by that shared stepper. Inputs such as entry price and held bars
must come from the episode state and must not use future information. This is a
benchmark implementation, not evidence of profitability or execution quality.
