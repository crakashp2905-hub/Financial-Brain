# Owner-facing economic report v1

`build_owner_economic_report` aggregates source-hashed closed trades by
strategy family, month, and recorded decision reasons. It reconciles gross
P&L less itemized fees to net realized P&L, reports gross losses and total
fees, and keeps open-position unrealized marks separate. Rejected candidates,
dated marks, regime/calendar robustness, matched-benchmark status, cost stress,
and the six production cash gates remain visible in the output.

An empty closed-trade cohort returns an insufficient-evidence status; an open
mark cannot be treated as a closed trade. Positive realized P&L is labelled
ready for review only when the supplied robustness reports pass their hash
checks, and blocked cash gates are appended to the status. The report always
sets physical cash trading authorization to false. Reason attribution is
explicitly non-additive when a trade has multiple recorded reasons.

The report summarizes caller-provided records and does not establish their
completeness, custody, or prospective availability. It does not make a causal
claim about why a strategy made money. Wiring to the durable paper ledger and
independent source evidence remains necessary for a production owner report.
