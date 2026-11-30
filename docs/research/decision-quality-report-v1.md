# Decision quality report v1

`build_decision_quality_report` combines forecast evidence and paper-trading outcomes only when
both carry the same exact evaluation cohort and sample count. It exposes forecast skill against
a named null, its confidence band, calibration method/status/Brier score, and—separately—gross
P&L, all-in costs, reconciled net INR P&L, its confidence band, and maximum drawdown.

The builder rejects mismatched cohorts, invalid confidence intervals, uncalibrated score ranges,
and net P&L that does not reconcile to gross less costs. It intentionally has no combined
"quality" score: predictive skill and trading economics answer different questions. The output
is neither execution authorization nor profitability certification. The API is available for
future common-cohort reports; existing forecast and paper-trading pipelines still need to call it.
