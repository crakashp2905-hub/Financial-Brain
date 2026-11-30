# Historical-block stress scenarios v1

`learning.stress_scenarios` can build contiguous historical blocks directly
from the canonical, digest-verified ForwardSessionRunner long-horizon risk
report. Portfolio returns and their paper-session report hashes are carried
into each block; margin fractions must arrive as a separate source-hashed,
point-in-time evidence map because stop-risk is not exchange margin. The helper
requires exact date coverage and rejects margin evidence later than the runner
session close. It then expands those historical return/margin blocks into a
versioned family containing the original block and four
deterministic scenarios: a one-point additive crash shock at the declared
stress index, return sign reversal after that index, return volatility
multiplication, and margin-fraction multiplication. Each scenario records the
source artifact hash, canonical block-content hash, exact perturbation
parameters, transformed paths, and scenario hash.

The helper verifies runner-report and margin-source integrity but does not fetch
margin records or establish their provider entitlement/authenticity. It does not
guarantee point-in-time representativeness, model cross-asset correlation, or
assert that the chosen shock magnitudes are plausible. Outputs are research
stress fixtures, not forecasts or probability-weighted scenarios.
