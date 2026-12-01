# Offline-RL performance slices v1

`learning.offline_rl_slices` summarizes supplied learned-policy net-utility
observations by volatility regime, market direction, sector, liquidity, and
capital bucket. Every row must carry every classification; unavailable
classifications must be explicit `UNKNOWN` values. Reports include attempted,
completed, failed, and mean net-utility counts; failures remain in the
denominator metadata and are not silently dropped. Input identities are
canonical-hash bound.

These descriptive slices do not adjust for confounding, multiplicity, or
small-sample uncertainty and cannot establish causality or profitability.
Actual policy results, point-in-time classifications, cost reconciliation,
minimum support rules, and inferential controls remain required before any
trading conclusion.
