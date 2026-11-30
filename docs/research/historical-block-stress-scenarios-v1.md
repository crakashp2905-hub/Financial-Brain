# Historical-block stress scenarios v1

`learning.stress_scenarios` expands hash-identified historical return/margin
blocks into a versioned family containing the original block and four
deterministic scenarios: a one-point additive crash shock at the declared
stress index, return sign reversal after that index, return volatility
multiplication, and margin-fraction multiplication. Each scenario records the
source artifact hash, canonical block-content hash, exact perturbation
parameters, transformed paths, and scenario hash.

The builder does not fetch or authenticate historical market blocks, guarantee
point-in-time representativeness, model cross-asset correlation, or assert that
the chosen shock magnitudes are plausible. The caller must provide and review
historical source lineage and perturbation parameters; outputs are stress
fixtures, not forecasts or probability-weighted scenarios.
