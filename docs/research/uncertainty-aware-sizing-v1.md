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

Each bootstrap observation declares a positive holding horizon. A bootstrap
report binds that horizon into its digest, and the sizing join rejects stress
scenario paths or policy outcomes whose declared session horizon differs. This
prevents accidental comparison of estimates covering different holding periods.
The declaration still depends on caller-supplied evidence and does not prove a
prospective matched study. The calculation does not account for portfolio
correlation or discrete lots, connect to the capital allocator, or authorize
trading. Prospective matched evaluation and input calibration remain necessary.
