# Temporal policy-risk state v1

`learning.temporal_risk_state` builds ordered policy observations from closing
equity and net session P&L. Each point reports drawdown from the running peak,
consecutive loss sessions, and remaining drawdown budget where the configured
budget is a fixed fraction of peak equity. It hashes the complete input and
output receipt. `temporal_risk_state_from_risk_report` accepts only the canonical
hash-verified, reconciled ForwardSessionRunner risk report and derives close
equity from its opening-equity and net-return observations.

`temporal_risk_policy_state_before` selects only the last completed session
strictly before the decision date and encodes drawdown, loss streak, and
remaining risk budget as a deterministic policy-state key. It fails closed if
no prior close exists. The encoded key hashes only that prior observation, so
appending future outcomes cannot alter an earlier policy input.

The builder does not model intraday drawdown or mark-to-market risk. The risk
budget fraction remains caller-provided and uncalibrated. The state key is
available to logged-support learners, but policy performance and budget
calibration require prospective paper evidence.
