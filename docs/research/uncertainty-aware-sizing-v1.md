# Uncertainty-aware policy sizing v1

`learning.uncertainty_sizing` can consume the existing episode-bootstrap Q
report and frozen stress-scenario family through
`study_uncertainty_aware_policy_size`. The study verifies both report digests,
requires one policy outcome per scenario with matching scenario hashes, and
requires reconciled costs for every bootstrap observation and scenario result.
It uses the bootstrap lower/upper interval and worst observed stress outcome,
subtracts the declared transaction cost once, abstains when the net lower
bound misses the hurdle or evidence is insufficient, and otherwise caps the
fraction by `risk_budget / stress_loss_per_unit` and the configured maximum.
Missing bootstrap support, stale report hashes, incomplete scenarios, or
unreconciled stress costs produce zero-size abstention.

The calculation assumes bootstrap and strategy stress outcomes share the same
return units and horizon; this relationship is recorded but still depends on
the caller's policy-simulation contract. It does not account for portfolio
correlation or discrete lots, connect to the capital allocator, or authorize
trading. Prospective matched evaluation and input calibration remain necessary.
