# Desk-specific benchmark contracts v1

`evaluation.desk_benchmarks` prevents cross-desk comparisons on a single
incompatible reference series. Its frozen contracts currently require:

| Desk | Asset | Benchmark type | Return basis |
| --- | --- | --- | --- |
| Swing | Equity | Equity total-return index | TRI decimal return |
| Intraday | Equity | Cash return | Decimal return |
| ETF | ETF | ETF total-return index | TRI decimal return |
| Options | Option | Risk-capital comparator | Basis points on the same explicit max-loss or margin-at-risk basis |
| Mutual fund | Mutual fund | Category total-return index | TRI decimal return |

Every comparison binds its horizon, benchmark ID, fixed capital basis, aligned
ordered market sessions, and explicit cash/no-trade days. The report hash captures
the plan and paired observations. A mean active return is descriptive only and
does not claim statistical significance or profitability.

## Limits

The contract does not source or authenticate benchmark returns, establish that an
index is investable or correctly adjusted for distributions, verify that every
exchange session is present, or infer a suitable options capital basis. It exposes
no futures or derivatives comparator beyond the specified option risk-capital
contract. Dependence-aware inference and prospective validation remain separate
gates.
