# Strategy-family economic status v1

`classify_family_status` derives one of the seven checklist labels from a
policy frozen before the evaluation window and a complete, source-hashed gate
record. Shadow evidence remains `SHADOW`; missing prospective proof remains
`PAPER_UNPROVEN`; candidate predictive/after-cost/risk gates may reach
`PAPER_PROMISING`; and `PAPER_CONFIRMED` requires at least 60 sessions,
independent-forward custody, positive net-alpha lower bound, cost-stress pass,
and risk acceptance. Explicit cash-review requests are further classified as
`CASH_REVIEW_ONLY` or `BROKER_APPROVAL_ELIGIBLE` based on cash, compliance,
permissions, rehearsal, and human-approval gates.

Every report retains the gate states and source hashes. It always sets both
`live_trading_authorized` and `broker_orders_authorized` to false. Gate reports
and source digests are caller supplied; this classifier does not authenticate
them or automatically ingest the prospective ledger. Thus the labels are
fail-closed classification outputs, not a launch approval or a profitability
claim. Production evidence integration and validation of gate calibration
remain open.
