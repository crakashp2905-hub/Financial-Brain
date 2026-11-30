# Financial baseline scorecard

`build_baseline_scorecard` consumes one chronologically ordered daily series. It
requires exact gross-return minus base-cost equals net-return reconciliation on
each date, consistent factor exposure coverage, unique ISO dates, and at least
20 observations before reporting a lower-tail CVaR. It reports annualized
turnover and cost drag, cumulative cost drag, compounded maximum drawdown,
worst-five-percent mean net return, fraction of sessions invested, and average
factor exposures as separate fields.

The caller supplies a source hash and realized dated inputs. The scorecard does
not verify that source against a ledger, infer factor returns, compare multiple
strategies, or claim statistical significance. It must be attached to a frozen
matched baseline cohort before it is used for candidate ranking.
