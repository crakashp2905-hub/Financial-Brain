# Temporal policy-risk state v1

`learning.temporal_risk_state` builds ordered policy observations from closing
equity and net session P&L. Each point reports drawdown from the running peak,
consecutive loss sessions, and remaining drawdown budget where the configured
budget is a fixed fraction of peak equity. It hashes the complete input and
output receipt. Earlier state rows depend only on values available through that
session; future observations do not rewrite prior states.

This builder does not reconcile equity/P&L to a paper ledger, model intraday
drawdown or mark-to-market risk, or source point-in-time episodes. The risk
budget fraction is caller-provided and uncalibrated, and the resulting features
are not wired to a learner yet.
