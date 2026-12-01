# Risk-model baselines v1

`learning.risk_baselines.estimate_ledoit_wolf_covariance` estimates a Ledoit–Wolf
shrunk covariance from a complete finite observations-by-assets return matrix. The
caller supplies `periods_per_year`; covariance is annualized by that factor. The exact
little-endian float64 input bytes, estimator identity, annualization factor, and resulting
matrix are hashed and returned with per-asset annualized volatility.

`evaluate_risk_baseline_suite` compares cash-aware momentum, volatility-targeted and robust
mean-variance policies on one frozen snapshot. When point-in-time factor loadings are
provided, each policy emits portfolio factor exposures. Every result also records the
covariance model identity and explicit gaps when covariance source hash or factor loadings
are absent. These diagnostics do not infer or fill missing factors.

This suite is a research benchmark, not a strategy signal. It does not establish that the
return panel is point-in-time complete, factor loadings are authoritative, covariance is
well calibrated, or the baseline earns profits. Governed factor sources, matched historical
and prospective paper comparisons, regime stress, and integration with the allocation gate
remain outstanding.

Focused verification is in `tests/test_risk_baselines.py`.
