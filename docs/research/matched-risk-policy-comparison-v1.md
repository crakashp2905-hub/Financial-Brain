# Matched risk-policy comparison v1

`learning.risk_policy_comparison` computes mean-return, mean-variance,
lower-tail CVaR utility, and downside-utility summaries for four policies over
the same frozen episode IDs and dataset hash. Each policy must supply gross
return and nonnegative cost on every episode; net returns are scored after
costs. The report binds the shared dataset hash, cost-model hash, episode IDs,
and objective penalties.

This is a descriptive comparison contract, not a replay runner. It does not
authenticate that the supplied hashes cover the actual input rows or that the
cost model reflects realistic Indian fees/slippage. The objective penalties and
tail level are caller supplied, and the report does not adjust for selection
multiplicity or authorize promotion.
