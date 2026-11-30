# Chronological block CVaR v1

`learning.risk_distribution.chronological_block_cvar_with_uncertainty` accepts
completed, date-ordered portfolio episodes with finite net returns and explicit
regime labels. It reports empirical loss VaR/CVaR and a seeded circular moving
block bootstrap interval, retaining local ordering within each sampled block.
Session dates must be unique and strictly increasing; at least 30 episodes and
two expected-tail observations are required.

This estimator does not read or reconcile the paper portfolio ledger, validate
fees/taxes/corporate actions, authenticate regime classifications, or stratify
bootstrap draws by regime. Block resampling reduces the iid-episode assumption
but does not eliminate long-memory or regime-switching bias. The result remains
research evidence only.
