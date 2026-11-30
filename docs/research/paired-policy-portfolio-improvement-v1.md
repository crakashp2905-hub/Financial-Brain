# Paired policy portfolio improvement report v1

`financial_brain.learning.policy_improvement` compares frozen candidate and
incumbent policies by the complete account's net return for every scheduled
exchange session. Inputs must include explicit cash/no-trade sessions at zero;
missing, unavailable, or reordered sessions fail the comparison. Returns are
paired on the same schedule. The report includes compounded net returns, mean
paired return difference, and the fraction of sessions in which the candidate
outperformed.

Each outcome represents reconciled whole-book P&L after posted costs, with
realized and unrealized inventory included in the caller's accounting evidence.
The report binds a SHA-256 evidence reference per policy and session and
different frozen policy hashes. It does not itself verify an external ledger;
callers must bind those hashes to immutable reconciliation receipts.

Evidence classes remain separate. Historical replay and simulator results can
be summarized, but do not count as forward observed improvement. Local paper
results are also distinct from independently attested forward observations.
Only paired prospective/independently-attested sessions with a positive mean
return difference are labeled observed improvement. This descriptive statistic
is not a confidence interval, proof of causal policy value, profitability
guarantee, or deployment authorization. The report always sets
`deployment_eligible` to false; independent OOS, prospective duration, costs,
capacity, and human approval gates still apply.

The current repository has no qualifying complete offline-policy cohort
demonstrating candidate-versus-incumbent prospective session outcomes. Therefore
SL-12-13 remains PARTIAL even though the measurement contract is implemented.
