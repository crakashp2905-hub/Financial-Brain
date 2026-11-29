# Past-only cross-sectional neutralization v1

`fit_past_only_neutralizer` estimates a frozen OLS relationship between a supplied signal and sector, size, liquidity, beta and corporate-action exposures using only historical feature rows. Every training observation must be strictly earlier than the decision timestamp and available no later than its own observation time. The fit records a canonical SHA-256 fingerprint of the exact training panel and its last training time. `PastOnlyNeutralizer.transform` accepts a single current cross-section at the frozen decision timestamp, applies the existing coefficients without refitting, and returns the residualized signal plus a fingerprint of the current panel.

Size, liquidity, beta and corporate-action exposures are standardized using training-only means and scales. Sector controls use past-sample dummy levels; unseen current sectors are rejected. A constant control cannot be estimated and is listed as unsupported, degrading the output rather than claiming neutralization. Rank-deficient designs fail closed.

## Limits

This is a reusable contract and estimator, not a migration of the existing neutralized-IC evaluation workflow or live feature pipeline. It has not established source coverage, point-in-time market capitalization, stable sector history, or corporate-action exposures for all equities. Existing research often uses log turnover as a size proxy. The model neutralizes descriptive cross-sectional signals; it does not prove predictive alpha or improve net trading performance. Production use still needs versioned exposure construction, walk-forward stability analysis, and prospective paper-trading validation.
