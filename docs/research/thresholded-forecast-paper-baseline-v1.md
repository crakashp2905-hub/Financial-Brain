# Thresholded forecast-to-paper baseline v1

`ThresholdedForecastBaseline` holds cash unless a valid point-in-time probability reaches its
frozen threshold. Before entry, `run_admissible_threshold_episode` calls a supplied paper
admissibility gate. The gate is expected to invoke `evaluate_trade_admissibility` with the
frozen strategy identity, approval, session/instrument eligibility, budget, volatility,
portfolio utility, executable quote, costed net estimate, confidence lower bound, economic
receipt, and strategy-freeze registry. Only a typed `TRADE` decision with no reasons, positive
net P&L, cohort and economic receipt hashes, and no broker authorization can proceed. Every
other state uses `ABSTAIN`/cash.

The resulting decision is evaluated by the shared paper stepper, which supplies simulated
fills, costs and realized accounting. The callback boundary must be wired to the production
admissibility evaluator by any caller; this baseline itself has no broker or order API and
cannot authorize live execution.
