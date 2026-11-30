# Zero-cost upper-bound versus settled base-cost diagnostic

`compare_zero_cost_upper_bound` reports the same candidate and episode outcomes
under two views: the observed gross return as a deliberately optimistic
zero-cost upper bound, and gross return less the settled base-cost debit. Inputs
are paired in basis points of the same notional, and a report rejects mixed
candidate, cohort, or cost-schedule identities and duplicate episodes. Pattern
summaries distinguish insufficient sample, no gross advantage, cost-dominated,
and after-cost-surviving means against a frozen hurdle. It also reports the
share of episodes whose positive gross outcome is erased by cost.

This descriptive diagnostic does not simulate whether removing costs changes
fill probability, validate source receipts itself, calculate statistical
confidence, or establish profitability. Production evidence requires the
caller to cryptographically reconcile the supplied hashes to frozen candidate
artifacts, a shared cohort, and realized paper cost ledger records. It must not
substitute a theoretical fee schedule for measured costs.
