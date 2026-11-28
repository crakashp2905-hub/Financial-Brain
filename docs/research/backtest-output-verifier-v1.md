# Backtest output verifier v1

`fb verify-backtest-output submission.json` accepts the versioned
`fb.backtest-submission.v1` envelope and recomputes a deliberately bounded set of
metrics from its closed-trade rows. The metric object must contain exactly the
supported fields, so omitted or additional reported metrics are not silently
treated as verified.

Each row has a unique `trade_id`, signed realized `gross_pnl_inr`, and nonnegative
`costs_inr`, all as decimal strings with at most two fractional digits. Each row
represents one fully closed trade. Net trade P&L is gross P&L less costs. The
verifier recomputes trade count, aggregate gross P&L, aggregate costs, net P&L,
net win rate, net profit factor, and net expectancy. Ratios use eight decimal
places; money is in INR and uses paise precision. Profit factor is `null` when
there are no losing trades.

Run it with:

```powershell
fb verify-backtest-output examples/backtest-submission.v1.json
```

Exit status is 0 when all submitted fields match, 1 when a supported metric is
fabricated or inconsistent, and 2 for malformed input or usage. `--output`
writes a machine-readable report and cannot overwrite the submission.

This verifies arithmetic against the supplied closed-trade rows. It does not
authenticate the source, prove ledger completeness, evaluate open positions,
recompute benchmarks or risk/statistical measures, or establish that a strategy
has an edge. Consumers must preserve the submitted ledger and its independent
source provenance; a self-authored ledger is not independent evidence.
